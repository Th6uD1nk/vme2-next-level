import os, re, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from vmee.listing import emulations, format_listing
from vmeg.blocks import find_blocks, kernel_mode
from vmeg.kernel import emit_statement, new_env, new_state
from vmeg.parser import declare_statements, kernel_statements
from vmeg.pipeline import apply_sat_op, assign_flow_buffers, build_table_op, compile_shift_op, emit_pipeline_op, evict_pass_ops, expand_flow, finalize_flow_pass, find_free_pe, flatten_flow, flow_operand, live_exports, lower_child_op, lower_flow_call, op_refs, place_in_pass, try_place_with_delays, unpack_compound, unpack_cond, unwrap_round
from vmeg.registry import check_calls, needed_prototypes, project_registry
from vmeg.selector import choose_opcode
from vmegc import render

def parse_kernel(source):
  block = next(item for item in find_blocks(source) if item[0] == "kernel")
  return kernel_mode(source, block), kernel_statements(source, block, {})

def expand_kernel(source):
  _, statements = parse_kernel(source)
  state, env = new_state(pipeline=True), new_env()
  for stmt in statements:
    emit_statement(stmt, env, [], state)
  return expand_flow(state, env)

class PipelineParserTest(unittest.TestCase):
  def test_pipeline_mode_and_flow_parsing(self):
    source = (
      "volatile Buffer a[16], out[16];\n.kernel p pipeline {\n  Transfer in0 = { memory: a, count: 15 }, dst = { memory: out, count: 15 };\n"
      "  .load { .transfer = in0; .scope = global; .offsets { .top0 = 0; } }\n  .flow {\n    .count = 15;\n    Slot s0 = top0 + 1, arr[2];\n"
      "    for i in 0..1 { Int c = i + 2; arr[i] = s0 + c; .slot = arr[i] & 0xff; }\n    .slot = (slot & 0xff) >> 2;\n  }\n  .store { .transfer = dst; .scope = global; }\n}\n"
    )
    mode, statements = parse_kernel(source)
    self.assertEqual(mode, "pipeline")
    self.assertEqual([item[0] for item in statements], ["transferdecl", "transferdecl", "load", "flow", "store"])
    self.assertEqual([item[0] for item in statements[3][1]], ["flowcount", "slotdecl", "slotset", "slotdecl", "for", "flowslot"])

  def test_pipeline_rejects_forbidden_constructs(self):
    cases = [(s, f"{d} declarations are not allowed in a pipeline kernel") for d in ("Agu", "Staging") for s in (f"{d} x;", f".flow {{ {d} x; }}")] + [
      (s, f"{w} not allowed in a pipeline kernel") for s, w in (
        (".pe0 { .spad = top0 + 1; }", ".pe0 is"), ("pe[0] { .spad = top0 + 1; }", "pe blocks are"),
        (".regs { .swen = 0; }", ".regs is"), ("icn xpcr = 1;", "icn is"), (".flow { icn xpcr = 1; }", "icn is"),
      )
    ] + [
      ("Transfer d = { memory: out, count: 3 }; .store { .transfer = d; .scope = global; .offsets { .base0 = 0; } }", ".offsets is not allowed on .store in a pipeline kernel"),
      (".flow { Transfer t = { memory: a, count: 3 }; }", "Transfer declarations must be outside .flow"), (".flow { .top0 = 0; }", "unknown attribute '.top0' of .flow (.count, .slot, .mode)"),
    ]
    for body, expected in cases:
      with self.subTest(body=body), self.assertRaisesRegex(ValueError, re.escape(expected)):
        parse_kernel(f".kernel p pipeline {{\n  {body}\n}}\n")

  def test_non_pipeline_rejects_flow_and_slot_while_declare_remains_valid(self):
    for bad, expected in ((".kernel d direct { .flow { .count = 3; } }\n", ".flow is only allowed in a pipeline kernel"), (".kernel d direct { Slot s; }\n", "Slot is only allowed in a pipeline kernel")):
      with self.assertRaisesRegex(ValueError, re.escape(expected)):
        parse_kernel(bad)
    with self.assertRaisesRegex(ValueError, "Slot is only allowed in a pipeline kernel"):
      declare_statements("@declare { Slot s; }\n", find_blocks("@declare { Slot s; }\n")[0])
    shared = "@declare { Agu a = { count: 3 }; Transfer t = { memory: buf, count: 3 }; }\n.kernel p pipeline {\n  .load { .transfer = t; .scope = global; .offsets { .top0 = 0; } }\n  .flow { .count = 3; .slot = top0 + 1; }\n}\n"
    self.assertEqual([item[0] for item in parse_kernel(shared)[1]], ["agudecl", "declaredtransfer", "load", "flow"])


class PipelineRegistryAndListingTest(unittest.TestCase):
  def test_registry_prototypes_calls_and_listing_for_pipeline_kernel(self):
    kernel_src = (
      "volatile Buffer a[16], out[16];\n@emulate \"pipe\"\n.kernel p pipeline {\n"
      "  Transfer in0 = { memory: a, count: 15 }, dst = { memory: out, count: 15 };\n"
      "  .load { .transfer = in0; .scope = global; .offsets { .top0 = 0; } }\n"
      "  .flow { .count = 15; .slot = top0 + 1; }\n  .store { .transfer = dst; .scope = global; }\n}\n"
    )
    caller_src = "@kernel p config | exec\nvoid run(void) { }\n"
    reg = project_registry([("p.vmeg.c", kernel_src), ("c.vmeg.c", caller_src)])
    entry = reg["kernels"]["p"][0]
    self.assertEqual((entry["mode"], entry["direct"]), ("pipeline", True))
    self.assertTrue(entry["stores"][0]["auto_store"])
    self.assertEqual(entry["stores"][0]["links"], [("BASE_0", 16, "", "out", False)])
    self.assertEqual(needed_prototypes(reg, "c.vmeg.c"), ["void p();"])
    self.assertEqual(check_calls(reg), [])
    warnings = check_calls(project_registry([("p.vmeg.c", kernel_src)]))
    self.assertEqual(len(warnings), 1)
    self.assertIn("kernel 'p' is never called", warnings[0][2])
    listed = format_listing(emulations(kernel_src), [])
    self.assertIn("kernel p (pipeline,", listed)
    self.assertIn("BASE_0  16 words  to out", listed)
    self.assertNotIn("<--", listed)


class PipelineFlowExpansionTest(unittest.TestCase):
  def test_expand_flow_unrolls_for_and_threads_slots_and_inputs(self):
    src = (
      "volatile Buffer buf[16];\n.kernel p pipeline {\n  Int base_k = 2;\n  Slot pre;\n"
      "  Transfer t = { memory: buf, count: 7 };\n  .load { .transfer = t; .scope = global; .offsets { .top0 = 0; .base2 = 0; } }\n"
      "  .flow {\n    .count = base_k + 5;\n    Slot arr[2], tag = top0 + base_k;\n"
      "    for i in 0..1 { arr[i] = tag + i; }\n    pre = arr[0] + arr[1];\n"
      "    .slot = pre * base2;\n    .slot = slot + arr[1];\n  }\n}\n"
    )
    flow = expand_kernel(src)
    self.assertEqual((flow["count"], flow["inputs"], flow["output"]), (7, ["BASE_2", "TOP_0"], 5))
    self.assertEqual([step["target"] for step in flow["steps"]], ["tag", "arr[0]", "arr[1]", "pre", None, None])
    self.assertEqual(flow["steps"][0]["expr"], ("bin", "+", ("name", "top0"), ("num", 2)))
    self.assertEqual(flow["steps"][5]["expr"], ("bin", "+", ("pipe_ref", 4), ("pipe_ref", 2)))
    self.assertEqual(expand_kernel(".kernel p pipeline { .flow { .count = 0; .slot = top0; } }\n")["count"], 0)
    self.assertEqual(expand_kernel(".kernel p pipeline { .flow { .count = 1023; .slot = top3; } }\n")["count"], 1023)

  def test_expand_flow_rejects_invalid_flow_slots_counts_and_vars(self):
    decl = "volatile Buffer buf[4];\n@declare { Agu a[1]; Staging g; Transfer t = { memory: buf, count: 1 }; }\n"
    cases = [
      (".kernel p pipeline { Int x = 1; }\n", "pipeline kernel needs a .flow block"),
      (".kernel p pipeline { .flow { .count = 1; .slot = top0; } .flow { .count = 1; .slot = top0; } }\n", "duplicate .flow block"),
      (".kernel p pipeline { .flow { .slot = top0; } }\n", ".flow needs .count and at least one .slot assignment"),
      (".kernel p pipeline { .flow { .count = 1; } }\n", ".flow needs .count and at least one .slot assignment"),
      (".kernel p pipeline { .flow { .count = 1; .count = 2; .slot = top0; } }\n", "duplicate .count in .flow"),
      (".kernel p pipeline { .flow { .count = -1; .slot = top0; } }\n", ".count in .flow must be a number from 0 to 2047"),
      (".kernel p pipeline { .flow { .count = 1024; .slot = top0; } }\n", ".count in .flow (1024) exceeds 1023 for .mode = split"),
      (".kernel p pipeline { .flow { .count = top0; .slot = top0; } }\n", ".count in .flow must be a number from 0 to 2047"),
      (".kernel p pipeline { Slot slot; }\n", "slot is reserved in a pipeline kernel"),
      (".kernel p pipeline { Slot s = top0; }\n", "Slot assignment must be inside .flow"),
      (".kernel p pipeline { .flow { .count = 1; .slot = slot + 1; } }\n", "'slot' is read before any .slot assignment"),
      (".kernel p pipeline { .flow { .count = 1; slot = top0; .slot = top0; } }\n", "unknown Slot variable 'slot'"),
      (".kernel p pipeline { Slot s; .flow { .count = 1; .slot = s; } }\n", "the Slot variable 's' is read before it is set"),
      (".kernel p pipeline { Slot s; .flow { .count = 1; s = top0; s = top1; .slot = s; } }\n", "the Slot variable 's' is already set"),
      (".kernel p pipeline { Slot s; .flow { .count = 1; .slot = s[0]; } }\n", "'s' is not an array"),
      (".kernel p pipeline { Slot a[2]; .flow { .count = 1; .slot = a; } }\n", "'a' is an array, write a[...]"),
      (".kernel p pipeline { Slot a[2]; .flow { .count = 1; .slot = a[2]; } }\n", "a[2]: index out of range (0 to 1)"),
      (".kernel p pipeline { .flow { .count = 1; .slot = top4; } }\n", "top4 is out of range (top0 to top3, base0 to base3)"),
      (".kernel p pipeline { .flow { .count = 1; .slot = missing; } }\n", "unknown variable 'missing' in .flow"),
      (".kernel p pipeline { .flow { .count = 1; .slot = missing[0]; } }\n", "unknown array 'missing' in .flow"),
      (decl + ".kernel p pipeline { .flow { .count = 1; .slot = a[0]; } }\n", "'a' is an Agu variable and cannot be used in .flow"),
      (decl + ".kernel p pipeline { .flow { .count = 1; .slot = g; } }\n", "'g' is a Staging variable and cannot be used in .flow"),
      (decl + ".kernel p pipeline { .flow { .count = 1; .slot = t; } }\n", "'t' is a Transfer variable and cannot be used in .flow"),
    ]
    for source, expected in cases:
      with self.subTest(source=source), self.assertRaisesRegex(ValueError, re.escape(expected)):
        expand_kernel(source)


class PipelineMicroOpBuilderTest(unittest.TestCase):
  def test_emit_flow_operand_and_build_table_op(self):
    ops, slot_refs, seen = [], {0: ("op_ref", 7)}, []
    def stub_lower(expr, cur_ops, cur_slots, compat):
      seen.append(expr)
      return ("op_ref", 9)
    self.assertEqual(emit_pipeline_op(ops, {"kind": "pass", "source": "TOP_0", "numbers": {}, "sat": None}), ("op_ref", 0))
    self.assertEqual(ops[0]["id"], 0)
    self.assertEqual(flow_operand(("op_ref", 2), ops, slot_refs, None, stub_lower), ("op_ref", 2))
    self.assertEqual(flow_operand(("pipe_ref", 0), ops, slot_refs, None, stub_lower), ("op_ref", 7))
    self.assertEqual(flow_operand(("name", "base2"), ops, slot_refs, None, stub_lower), "BASE_2")
    self.assertEqual(flow_operand(("num", 99), ops, slot_refs, None, stub_lower), ("op_ref", 1))
    self.assertEqual(ops[1], {"id": 1, "kind": "cst", "source": None, "numbers": {"c": 99}, "sat": None})
    self.assertEqual(flow_operand(("bin", "+", ("name", "top0"), ("num", 1)), ops, slot_refs, None, stub_lower), ("op_ref", 9))
    self.assertEqual(len(seen), 1)
    ref_shf = build_table_op("add_shf", {"a": ("pipe_ref", 0), "b": ("name", "top1"), "n": ("num", 3)}, ops, slot_refs, None, stub_lower)
    self.assertEqual((ref_shf, ops[2]["back"], ops[2]["front"], ops[2]["numbers"]), (("op_ref", 2), ("op_ref", 7), "TOP_1", {"n": 3}))
    self.assertEqual(ops[build_table_op("bak_shr", {"x": ("name", "top0"), "n": ("num", 4)}, ops, slot_refs, None, stub_lower)[1]]["shift"], 4)
    self.assertEqual(ops[build_table_op("cst", {"c": ("num", 12)}, ops, slot_refs, None, stub_lower)[1]]["source"], None)
    with self.assertRaisesRegex(ValueError, "clamp low must be a number"):
      build_table_op("clamp", {"x": ("name", "top0"), "low": ("name", "top1"), "high": ("num", 5)}, ops, slot_refs, None, stub_lower, label="clamp")
    with self.assertRaisesRegex(ValueError, "the shift must be 0 to 63"):
      build_table_op("bak_shr", {"x": ("name", "top0"), "n": ("num", 64)}, ops, slot_refs, None, stub_lower)

  def test_unwrap_round_and_apply_sat_op(self):
    inner = ("bin", "+", ("name", "top0"), ("name", "top1"))
    self.assertEqual(unwrap_round(inner), (inner, False))
    self.assertEqual(unwrap_round(("call", "round", [inner])), (inner, True))
    self.assertEqual(unwrap_round(("call", "sat", [("call", "round", [inner]), ("num", 8)])), (("call", "sat", [inner, ("num", 8)]), True))
    ops = []
    def stub_add(expr, cur_ops, cur_slots, compat):
      return emit_pipeline_op(cur_ops, {"kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None})
    def nested_sat(expr, cur_ops, cur_slots, compat):
      return apply_sat_op(expr, cur_ops, cur_slots, compat, stub_add)
    slots = {0: emit_pipeline_op(ops, {"kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None})}
    self.assertEqual(apply_sat_op(("call", "sat", [("name", "top0"), ("num", 8)]), ops, slots, None, stub_add), ("op_ref", 1))
    self.assertEqual((ops[1]["kind"], ops[1]["source"], ops[1]["sat"]), ("pass", "TOP_0", 8))
    self.assertEqual(apply_sat_op(("call", "sat", [("pipe_ref", 0), ("num", 6)]), ops, slots, None, stub_add), ("op_ref", 2))
    self.assertIsNone(ops[0]["sat"])
    self.assertEqual((ops[2]["kind"], ops[2]["source"], ops[2]["sat"]), ("pass", ("op_ref", 0), 6))
    self.assertEqual(ops[apply_sat_op(("call", "sat", [("num", 12), ("num", 5)]), ops, slots, None, stub_add)[1]]["kind"], "cst")
    self.assertEqual(ops[3]["sat"], 5)
    self.assertEqual(ops[apply_sat_op(("call", "sat", [inner, ("num", 7)]), ops, slots, None, stub_add)[1]]["sat"], 7)
    self.assertEqual(apply_sat_op(("call", "sat", [("call", "sat", [inner, ("num", 8)]), ("num", 4)]), ops, slots, None, nested_sat), ("op_ref", 6))
    self.assertEqual((ops[5]["sat"], ops[6]["kind"], ops[6]["source"], ops[6]["sat"]), (8, "pass", ("op_ref", 5), 4))
    for bad, fn, msg in (
      (("call", "round", []), unwrap_round, "round takes 1 argument"),
      (("call", "round", [("call", "round", [inner])]), unwrap_round, "an operation takes only one round"),
      (("call", "sat", [inner]), lambda e: apply_sat_op(e, ops, slots, None, stub_add), "sat takes 2 arguments"),
      (("call", "sat", [inner, ("name", "top0")]), lambda e: apply_sat_op(e, ops, slots, None, stub_add), "sat bits must be a number"),
      (("call", "sat", [inner, ("num", 32)]), lambda e: apply_sat_op(e, ops, slots, None, stub_add), "sat bits out of range"),
    ):
      with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, msg):
        fn(bad)

  def test_compile_shift_op(self):
    def stub_lower(expr, cur_ops, cur_slots, compat):
      if expr[0] == "call" and expr[1] == "sat":
        return apply_sat_op(expr, cur_ops, cur_slots, compat, stub_lower)
      if expr[1] == "&":
        return emit_pipeline_op(cur_ops, {"kind": "and_cst", "source": "TOP_0", "numbers": {"c": 255}, "sat": None})
      if expr[3] == ("num", 5):
        return emit_pipeline_op(cur_ops, {"kind": "add_cst", "source": "TOP_0", "numbers": {"c": 5}, "sat": None})
      return emit_pipeline_op(cur_ops, {"kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None})
    ops = []
    slots = {0: emit_pipeline_op(ops, {"kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None})}
    add_e, and_e, cst_e = ("bin", "+", ("name", "top0"), ("name", "top1")), ("bin", "&", ("name", "top0"), ("num", 255)), ("bin", "+", ("name", "top0"), ("num", 5))
    self.assertEqual(compile_shift_op(("bin", ">>", ("call", "sat", [("call", "round", [add_e]), ("num", 8)]), ("num", 2)), ops, slots, None, stub_lower), ("op_ref", 1))
    self.assertEqual((ops[1]["kind"], ops[1]["sat"], ops[1]["shift"], ops[1]["round"]), ("add", 8, 2, True))
    self.assertEqual(compile_shift_op(("bin", ">>", and_e, ("num", 2)), ops, slots, None, stub_lower), ("op_ref", 3))
    self.assertEqual((ops[2]["kind"], ops[3]["kind"], ops[3]["source"], ops[3]["numbers"], ops[3]["shift"]), ("and_cst", "add_cst", ("op_ref", 2), {"c": 0}, 2))
    self.assertEqual(compile_shift_op(("bin", ">>", cst_e, ("num", 2)), ops, slots, None, stub_lower, round_flag=True), ("op_ref", 5))
    self.assertEqual((ops[4].get("shift"), ops[5]["kind"], ops[5]["numbers"], ops[5]["shift"]), (None, "add_cst", {"c": 2}, 2))
    self.assertEqual(ops[compile_shift_op(("bin", "<<", add_e, ("num", 3)), ops, slots, None, stub_lower)[1]]["kind"], "shl_cst")
    self.assertEqual(ops[compile_shift_op(("bin", ">>>", add_e, ("num", 1)), ops, slots, None, stub_lower)[1]]["kind"], "shr_cst_u")
    self.assertEqual(ops[compile_shift_op(("bin", ">>", ("pipe_ref", 0), ("num", 4)), ops, slots, None, stub_lower)[1]]["source"], ("op_ref", 0))
    self.assertIsNone(ops[0].get("shift"))
    self.assertIsNone(compile_shift_op(("bin", "<<", ("name", "top0"), ("name", "top1")), ops, slots, None, stub_lower))
    for bad, rf, msg in (
      (("bin", ">>", ("call", "round", [add_e]), ("num", 2)), True, "only one round"),
      (("bin", ">>", ("name", "top0"), ("name", "top1")), True, "must be a number"),
      (("bin", ">>", add_e, ("num", 64)), False, "0 to 63"),
      (("bin", "<<", add_e, ("num", 2)), True, "not left shift"),
      (("bin", ">>>", add_e, ("num", 2)), True, "not >>>"),
    ):
      with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, msg):
        compile_shift_op(bad, ops, slots, None, stub_lower, rf)

  def test_unpack_cond_and_compound(self):
    ops, slots, calls = [], {}, []
    def stub_lower(expr, cur_ops, cur_slots, compat):
      calls.append(expr)
      return emit_pipeline_op(cur_ops, {"kind": "stub", "expr": expr})
    self.assertEqual(lower_child_op(("name", "top0"), ops, slots, None, stub_lower), ("name", "top0"))
    self.assertEqual(lower_child_op(("num", 7), ops, slots, None, stub_lower), ("num", 7))
    self.assertEqual(len(calls), 0)
    a1, b2 = ("bin", "+", ("name", "top0"), ("num", 1)), ("bin", "*", ("name", "base0"), ("num", 2))
    neg_u = unpack_cond(("cond", ("bin", "&", a1, ("num", 4)), ("neg", b2), b2), ops, slots, None, stub_lower)
    self.assertEqual(neg_u, ("cond", ("bin", "&", ("op_ref", 0), ("num", 4)), ("neg", ("op_ref", 1)), ("op_ref", 1)))
    self.assertEqual(choose_opcode(neg_u, None)[0], "sel_neg")
    calls.clear()
    ads_u = unpack_cond(("cond", ("bin", "&", a1, ("num", 4)), ("bin", "-", a1, ("num", 3)), ("bin", "+", a1, ("num", 3))), ops, slots, None, stub_lower)
    self.assertEqual((len(calls), choose_opcode(ads_u, None)[0]), (1, "sel_ads"))
    zer_u = unpack_cond(("cond", ("bin", "&", a1, ("num", 4)), ("num", 0), ("num", 9)), ops, slots, None, stub_lower)
    self.assertEqual(choose_opcode(zer_u, None)[0], "sel_cst_zer")
    self.assertEqual(unpack_cond(("cond", a1, ("num", 2), ("num", 3)), ops, slots, None, stub_lower), ("cond", ("op_ref", 4), ("num", 2), ("num", 3)))
    self.assertEqual(choose_opcode(unpack_compound(("not", ("bin", "&", a1, ("name", "base1"))), ops, slots, None, stub_lower), None)[0], "nand")
    self.assertEqual(choose_opcode(unpack_compound(("bin", "*", a1, b2), ops, slots, None, stub_lower), None)[0], "mul")

  def test_lower_flow_call(self):
    def stub_lower(expr, cur_ops, cur_slots, compat):
      return emit_pipeline_op(cur_ops, {"kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None})
    ops = []
    slots = {0: emit_pipeline_op(ops, {"kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None})}
    add_e = ("bin", "+", ("name", "top0"), ("name", "top1"))
    self.assertEqual(ops[lower_flow_call(("call", "sat", [("name", "top0"), ("num", 8)]), ops, slots, None, stub_lower)[1]], {"id": 1, "kind": "pass", "source": "TOP_0", "numbers": {}, "sat": 8})
    self.assertEqual(ops[lower_flow_call(("call", "round", [("bin", ">>", add_e, ("num", 2))]), ops, slots, None, stub_lower)[1]]["shift"], 2)
    self.assertTrue(ops[2]["round"])
    self.assertTrue(ops[lower_flow_call(("call", "round", [add_e]), ops, slots, None, stub_lower)[1]]["round"])
    r_pipe = lower_flow_call(("call", "round", [("pipe_ref", 0)]), ops, slots, None, stub_lower)
    self.assertEqual((ops[r_pipe[1]]["kind"], "round" in ops[r_pipe[1]], "round" in ops[0]), ("pass", False, False))
    r_clp = lower_flow_call(("call", "clamp", [add_e, ("num", -5), ("num", 5)]), ops, slots, None, stub_lower)
    self.assertEqual((ops[r_clp[1]]["kind"], ops[r_clp[1]]["source"][0], ops[r_clp[1]]["numbers"]), ("clamp", "op_ref", {"low": -5, "high": 5}))
    r_shrcst = lower_flow_call(("call", "shrcst", [("name", "top0"), ("num", 3)]), ops, slots, None, stub_lower)
    self.assertEqual((ops[r_shrcst[1]]["kind"], ops[r_shrcst[1]]["numbers"]), ("shr_cst", {"c": 3}))
    for bad, msg in (
      (("call", "round", []), "1 argument"),
      (("call", "round", [("call", "round", [("name", "top0")])]), "only one round"),
      (("call", "clamp", [("name", "top0")]), "clamp takes 3 arguments"),
      (("call", "bogus", [("name", "top0")]), "unknown operation 'bogus'"),
    ):
      with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, msg):
        lower_flow_call(bad, ops, slots, None, stub_lower)

  def test_flatten_flow_nested_dag_and_pipeline_splits(self):
    dag_src = (
      ".kernel p pipeline {\n  .flow {\n    .count = 15;\n"
      "    Slot a = (top0 + top1) * (base0 - base1);\n    Slot b = (a & 0xff) >> 2;\n"
      "    .slot = (b << 3) + round((top0 + top1) >> 1);\n    .slot = slot;\n  }\n}\n"
    )
    dag = flatten_flow(expand_kernel(dag_src))
    self.assertEqual([op["kind"] for op in dag["operations"]], ["add", "sub", "mul", "and_cst", "add_cst", "shl_cst", "add", "add"])
    self.assertEqual((dag["operations"][2]["target"], dag["operations"][4]["target"], dag["output"]), ("a", "b", 7))
    self.assertEqual((dag["operations"][4]["numbers"], dag["operations"][4]["shift"], dag["operations"][6]["shift"], dag["operations"][6]["round"]), ({"c": 0}, 2, 1, True))
    self.assertEqual([op["kind"] for op in flatten_flow(expand_kernel(".kernel p pipeline { .flow { .count = 7; .slot = ~(((top0 + 1) & 4) ? -(top1 * 2) : (top1 * 2)) >> 2; } }\n"))["operations"]], ["add_cst", "mul_cst", "sel_neg", "not", "add_cst"])
    self.assertEqual(flatten_flow(expand_kernel(".kernel p pipeline { .flow { .count = 3; .slot = -top0; } }\n"))["operations"][0]["numbers"], {"c": 0})
    self.assertEqual([op["kind"] for op in flatten_flow(expand_kernel(".kernel p pipeline { .flow { .count = 3; .slot = top0 << (base0 & 7); } }\n"))["operations"]], ["and_cst", "shl_reg"])
    self.assertEqual(flatten_flow(expand_kernel(".kernel p pipeline { .flow { .count = 3; .slot = top0; } }\n"))["operations"][0]["kind"], "pass")
    self.assertEqual(flatten_flow(expand_kernel(".kernel p pipeline { .flow { .count = 3; .slot = 7; } }\n"))["operations"][0]["kind"], "cst")
    self.assertEqual([op["kind"] for op in flatten_flow(expand_kernel(".kernel p pipeline { .flow { .count = 3; .slot = (top0 & 0xff) >> 2; } }\n"), "fat")["operations"]], ["and_cst", "add_cst"])
    for expr, msg in (
      ("top0 / 2", "unsupported operator '/'"),
      ("top0 == 0", "no opcode covers this expression"),
      ("((top0 + 1) & 4) ? top1 : base0", "no opcode covers this expression"),
    ):
      with self.subTest(expr=expr), self.assertRaisesRegex(ValueError, msg):
        flatten_flow(expand_kernel(f".kernel p pipeline {{ .flow {{ .count = 1; .slot = {expr}; }} }}\n"))


class PipelineSchedulerTest(unittest.TestCase):
  def test_op_refs_and_place_in_pass(self):
    cst = {"id": 0, "kind": "cst", "source": None, "numbers": {"c": 1}, "sat": None}
    add = {"id": 1, "kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None}
    mul = {"id": 2, "kind": "mul_cst", "source": ("op_ref", 1), "numbers": {"c": 3}, "sat": None}
    sec = {"id": 3, "kind": "add_cst", "source": ("op_ref", 2), "numbers": {"c": 1}, "sat": None}
    ind = {"id": 4, "kind": "and_cst", "source": "BASE_0", "numbers": {"c": 255}, "sat": None}
    self.assertEqual((op_refs(cst), op_refs(add), op_refs(sec)), ([], [("front", "TOP_0"), ("back", "TOP_1")], [("source", ("op_ref", 2))]))
    pes, in_pass = [], {}
    for op in (add, mul, sec, ind):
      self.assertTrue(place_in_pass(op, pes, in_pass))
    self.assertEqual((len(pes), pes[0]["primary"]["id"], pes[0]["secondary"]["id"], pes[1]["primary"]["id"], pes[1]["secondary"]["id"]), (2, 1, 4, 2, 3))
    self.assertEqual((in_pass[1], in_pass[2], in_pass[3], in_pass[4]), (1, 2, 3, 1))
    self.assertTrue(place_in_pass({"id": 5, "kind": "mul_cst", "source": "TOP_0", "numbers": {"c": 2}, "sat": None}, pes, in_pass))
    self.assertTrue(place_in_pass({"id": 6, "kind": "mul_cst", "source": "TOP_1", "numbers": {"c": 2}, "sat": None}, pes, in_pass))
    self.assertFalse(place_in_pass({"id": 7, "kind": "mul_cst", "source": "TOP_2", "numbers": {"c": 2}, "sat": None}, pes, in_pass))
    self.assertTrue(place_in_pass({"id": 8, "kind": "add_cst", "source": ("op_ref", 5), "numbers": {"c": 1}, "sat": None}, pes, in_pass))
    self.assertEqual(pes[2]["secondary"]["id"], 8)
    self.assertTrue(place_in_pass({"id": 9, "kind": "add_cst", "source": ("op_ref", 6), "numbers": {"c": 1}, "sat": None}, pes, in_pass))
    self.assertIsNone(find_free_pe(cst, pes))
    self.assertFalse(place_in_pass({"id": 10, "kind": "add_cst", "source": "TOP_0", "numbers": {"c": 1}, "sat": None}, pes, in_pass))

  def test_try_place_with_delays(self):
    op0 = {"id": 0, "kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None}
    op1 = {"id": 1, "kind": "mul", "front": ("op_ref", 0), "back": "BASE_0", "numbers": {}, "sat": None}
    op2 = {"id": 2, "kind": "add", "front": "BASE_1", "back": ("op_ref", 1), "numbers": {}, "sat": None}
    pes, in_pass, next_id = [], {}, [10]
    self.assertTrue(try_place_with_delays(op0, pes, in_pass, next_id) and next_id == [10])
    self.assertTrue(try_place_with_delays(op1, pes, in_pass, next_id) and next_id == [11])
    self.assertEqual((pes[0]["secondary"]["kind"], pes[0]["secondary"]["delay"], pes[1]["primary"]["back"], in_pass[1]), ("pass", True, ("op_ref", 10), 2))
    self.assertTrue(try_place_with_delays(op2, pes, in_pass, next_id) and next_id == [13])
    self.assertEqual((pes[1]["secondary"]["id"], pes[2]["primary"]["id"], pes[2]["secondary"]["id"], in_pass[2]), (11, 12, 2, 3))
    pes.append({"primary": {"id": 90, "kind": "cst", "source": None, "numbers": {"c": 0}, "sat": None}, "secondary": None})
    snap = ([dict(pe) for pe in pes], dict(in_pass), list(next_id))
    self.assertFalse(try_place_with_delays({"id": 3, "kind": "add", "front": "TOP_2", "back": ("op_ref", 2), "numbers": {}, "sat": None}, pes, in_pass, next_id))
    self.assertEqual((pes, in_pass, next_id), snap)

  def test_live_exports_and_evict_pass_ops(self):
    op0 = {"id": 0, "kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None}
    op1 = {"id": 1, "kind": "sub", "front": "BASE_0", "back": "BASE_1", "numbers": {}, "sat": None}
    delay = {"id": 10, "kind": "pass", "source": "TOP_2", "numbers": {}, "sat": None, "delay": True}
    op2 = {"id": 2, "kind": "add", "front": ("op_ref", 1), "back": ("op_ref", 10), "numbers": {}, "sat": None}
    op3 = {"id": 3, "kind": "add_cst", "source": "TOP_3", "numbers": {"c": 1}, "sat": None}
    op4 = {"id": 4, "kind": "add", "front": ("op_ref", 0), "back": ("op_ref", 2), "numbers": {}, "sat": None}
    ops_map = {op["id"]: op for op in (op0, op1, op2, op3, op4)}
    pes = [{"primary": op0, "secondary": op1}, {"primary": delay, "secondary": op3}, {"primary": op2, "secondary": None}]
    self.assertEqual(live_exports(pes, 3, [4], ops_map), {0, 2, 3})
    self.assertEqual(live_exports(pes, 4, [4], ops_map), {0, 2})
    evicted = evict_pass_ops(1, pes, ops_map)
    self.assertEqual(set(evicted), {1, 2})
    self.assertEqual(pes, [{"primary": op0, "secondary": None}, {"primary": op3, "secondary": None}])

  def test_finalize_flow_pass(self):
    op0 = {"id": 0, "kind": "add", "front": "TOP_0", "back": "TOP_1", "numbers": {}, "sat": None, "depth": 1}
    op1 = {"id": 1, "kind": "sub", "front": "BASE_0", "back": "BASE_1", "numbers": {}, "sat": None, "depth": 1}
    op2 = {"id": 2, "kind": "add", "front": ("op_ref", 0), "back": ("op_ref", 1), "numbers": {}, "sat": None}
    ops_map = {0: op0, 1: op1, 2: op2}
    pes, pend = [{"primary": dict(op0), "secondary": dict(op1)}], [2]
    rec = finalize_flow_pass(pes, 2, pend, ops_map, 0)
    self.assertEqual((len(pes), pend, pes[0]["output_unit"], pes[1]["output_unit"]), (2, [2], "primary", "primary"))
    self.assertEqual((rec["exports"], rec["imports"], rec["inputs"]), ([0, 1], [], ["BASE_0", "BASE_1", "TOP_0", "TOP_1"]))
    op3 = {"id": 3, "kind": "add", "front": ("op_ref", 99), "back": "TOP_2", "numbers": {}, "sat": None, "depth": 1}
    op4 = {"id": 4, "kind": "add_cst", "source": "TOP_3", "numbers": {"c": 1}, "sat": None, "depth": 1}
    op5 = {"id": 5, "kind": "add_cst", "source": "BASE_2", "numbers": {"c": 2}, "sat": None, "depth": 1}
    full = [{"primary": dict(op0), "secondary": dict(op1)}, {"primary": dict(op3), "secondary": None}, {"primary": dict(op4), "secondary": None}, {"primary": dict(op5), "secondary": None}]
    pend2 = [2]
    rec2 = finalize_flow_pass(full, 5, pend2, {**ops_map, 3: op3, 4: op4, 5: op5}, 1)
    self.assertEqual((pend2, full[0]["secondary"], rec2["exports"], rec2["imports"]), ([1, 2], None, [0, 5], [99]))
    self.assertEqual((full[3]["primary"]["pass"], full[3]["primary"]["pe"], full[3]["primary"]["unit"]), (1, 3, "primary"))


class PipelineCodegenTest(unittest.TestCase):
  def render_pipe(self, body, loads=".top0 = 0;", count=7):
    src = (
      f"volatile Buffer a[{count + 1}], out[{count + 1}];\n.kernel p pipeline {{\n"
      f"  Transfer tin = {{ memory: a, count: {count} }}, tout = {{ memory: out, count: {count} }};\n"
      f"  .load {{ .transfer = tin; .scope = global; .offsets {{ {loads} }} }}\n"
      f"  .flow {{\n    .count = {count};\n{body}\n  }}\n  .store {{ .transfer = tout; .scope = global; }}\n}}\n"
      "@kernel p config | exec\nvoid run(void) { }\n"
    )
    return render(src, find_blocks(src), "t.vmeg.c")

  def test_one_pass_logic_shift_packing_agus_and_auto_store(self):
    out = self.render_pipe("    .slot = (top0 & 0xff) >> 1;")
    fn = out.partition("void p() {")[2].partition("}")[0]
    self.assertNotIn("VME_BASE_ADDR", fn)
    for expected in (
      "vme_pe0(vme_fu(PRIMARY), vme_mux(NONE, TOP_0), fu_code(OP_AND_CST));",
      "vme_pe0(vme_fu(SECONDARY), vme_mux(NONE, STAGING_0), fu_code(OP_ADD_CST), 1);",
      "vme_pe0(agu_top(MODE), VME_DEF_MODE);", "vme_pe0(agu_write(MODE), VME_DEF_MODE, vme_cyc(9));",
      "vme_icn(AGU_TOP, 0x55545550);", "vme_icn(AGU_WRITE, 0x55545550);", "vme_icn(SWEN, fu_on(0b1000));",
      "  vmeLibStart();\n", "  vmeLibProcessAsync();\n  vmeLibFinishAsync();\n",
    ):
      self.assertIn(expected, fn)
    self.assertIn("pToutStore(out, VME_BASE_BUFF0_WOFF);", out)

  def test_multipass_balanced_pairs_deltas_and_pingpong_store(self):
    for n, pairs, mids, procd, store in ((8, 1, 1, 2, "VME_BASE_BUFF1_WOFF + 0x400"), (16, 2, 1, 3, "VME_BASE_BUFF1_WOFF"), (24, 2, 2, 4, "VME_BASE_BUFF1_WOFF + 0x400")):
      with self.subTest(n=n):
        out = self.render_pipe("    .slot = ((top0 & 0xff) >> 1) + 1;\n" + "".join("    .slot = slot + 1;\n" for _ in range(n)))
        fn = out.partition("void p() {")[2].partition("}")[0]
        self.assertEqual((fn.count("  vmeLibStart();"), fn.count("  _vmeLibStart();"), fn.count("  vmeLibProcessAsync();"), fn.count("  vmeLibFinishAsync();")), (pairs, mids, procd, pairs))
        self.assertIn(f"pToutStore(out, {store});", out)
        if n == 8:
          delta = fn.partition("_vmeLibStart();")[2]
          self.assertIn("vme_pe3(vme_fu(PRIMARY), 0);", delta)
          self.assertIn("vme_icn(SWEN, fu_on(0b0000));", delta)

  def test_reservations_cross_bank_spill_and_limits(self):
    out = self.render_pipe("    Slot s0 = base0 + 1;\n    .slot = top0 + 2;\n" + "".join("    .slot = slot + 1;\n" for _ in range(6)) + "    .slot = slot + s0 + base0;", ".top0 = 0; .base0 = 0;")
    self.assertIn("vme_pe0(agu_write(MODE), VME_DEF_MODE, 0x800, vme_cyc(6));", out)
    wr_hex = int(re.search(r"vme_icn\(AGU_WRITE, (0x[0-9a-f]+)\);", out).group(1), 16)
    nibbles = [(wr_hex >> 4 * i) & 0xf for i in range(8)]
    self.assertTrue(all((n & 0xc) != 0x4 for n in nibbles) and not (nibbles[4] & 8))
    self.assertIn("pToutStore(out, VME_BASE_BUFF1_WOFF + 0x400);", out)
    sched = {"count": 511, "inputs": ["TOP_0"], "output": 0, "passes": [{"pass_id": 0, "inputs": ["TOP_0"], "imports": [], "pes": [{"pe": 0, "export": 0}]}]}
    with self.assertRaisesRegex(ValueError, "exceed a 1024-word half"):
      assign_flow_buffers(sched, [{"links": [("TOP_0", 512, "600", "a", False)]}])
    full_loads = [{"links": [(f"BASE_{b}", 1500, "", f"m{b}", False) for b in range(4)]}]
    with self.assertRaisesRegex(ValueError, "more than 8 scratchpad half-buffers"):
      assign_flow_buffers(sched, full_loads)

  def test_pipeline_errors_and_linear_selector(self):
    no_flow = ".kernel p pipeline { Int x = 1; }\n@kernel p config | exec\nvoid r(void) { }\n"
    with self.assertRaisesRegex(ValueError, "needs a .flow block"):
      render(no_flow, find_blocks(no_flow), "t.vmeg.c")
    bad_act = "volatile Buffer a[4];\n.kernel p pipeline { Transfer t = { memory: a, count: 3 }; .load { .transfer = t; .scope = global; .offsets { .top0 = 0; } } .flow { .count = 3; .slot = top0 + 1; } }\n@kernel p async\nvoid r(void) { }\n"
    with self.assertRaisesRegex(ValueError, "must be called with config | exec"):
      render(bad_act, find_blocks(bad_act), "t.vmeg.c")

  def test_async_block_distributes_across_extended_and_pipeline_stages(self):
    ext = (
      ".kernel k extended {\n"
      "  Agu r = { count: 3 };\n  Agu w = { count: 3, cyc: auto };\n  Staging a, b;\n"
      "  .pe0 { .top = r; a = top0; }\n  .pe4 { .write = w; b = a; .spad = b; }\n}\n"
      "void f() {\n  @kernel k config | exec {\n    .async { s0(); }\n    .async { s1(); }\n    .async { s2(); }\n  }\n}\n"
    )
    out = render(ext, find_blocks(ext), "t.vmeg.c")
    self.assertIn("void kStage0()", out)
    self.assertIn("void kStage1()", out)
    self.assertIn("vmeLibStart();\n    kStage0();\n    vmeLibProcessAsync();\n    s0();\n    _vmeLibStart();\n    kStage1();\n    vmeLibProcessAsync();\n    s1();\n    s2();\n    vmeLibFinishAsync();", out)

    pipe = (
      "volatile Buffer a[4], out[4];\n.kernel p pipeline {\n"
      "  Transfer tin = { memory: a, count: 3 };\n  Transfer tout = { memory: out, count: 3 };\n"
      "  .load { .transfer = tin; .scope = global; .offsets { .top0 = 0; } }\n"
      "  .flow {\n    .count = 3;\n    .slot = ((top0 & 0xff) >> 1) + 1;\n"
      + "".join("    .slot = slot + 1;\n" for _ in range(24))
      + "  }\n  .store { .transfer = tout; .scope = global; }\n}\n"
      "void f() {\n  @kernel p config | exec {\n    .async {}\n    .async { s1(); }\n    .async { s2(); }\n    .async { s3(); }\n  }\n}\n"
    )
    out = render(pipe, find_blocks(pipe), "t.vmeg.c")
    for stage in ("pStage0", "pStage1", "pStage2", "pStage3"):
      self.assertIn(f"void {stage}()", out)
    expected = (
      "vmeLibStart();\n    pStage0();\n    vmeLibProcessAsync();\n    _vmeLibStart();\n    pStage1();\n    vmeLibProcessAsync();\n    s1();\n    vmeLibFinishAsync();\n"
      "    vmeLibStart();\n    pStage2();\n    vmeLibProcessAsync();\n    s2();\n    _vmeLibStart();\n    pStage3();\n    vmeLibProcessAsync();\n    s3();\n    vmeLibFinishAsync();"
    )
    self.assertIn(expected, out)
    tree = ("name", "top0")
    for _ in range(25):
      tree = ("bin", "+", tree, ("num", 1))
    self.assertEqual(choose_opcode(tree, "minimal")[0], "add_cst")

  def test_pipeline_task39_features(self):
    src = (
      "volatile Buffer o1[8];\n.kernel p pipeline {\n  .params { int n; int off; }\n"
      "  Transfer t1 = { memory: o1, count: n - 1 };\n  Transfer(Halves) t2 = { memory: dst, count: n - 1, step: 6 };\n"
      "  Slot s1, s2;\n  .load { .scope = spad; .offsets { .top0 = 0; .base0 = 1024; } }\n"
      "  .flow { .count = n - 1; s1 = abs(top0 + off); s2 = max(base0, 0); }\n"
      "  .store { .transfer = t1; .scope = global; .from = s1; }\n  .store { .transfer = t2; .from = s2; }\n}\n"
      "void run(int cnt, int k, short* y) {\n  @kernel p config { .params = { n: cnt, off: k }; }\n"
      "  volatile Buffer(void)* dst = y;\n  @kernel p exec { .params = { n: cnt, off: k }; }\n}\n"
    )
    out = render(src, find_blocks(src), "t.vmeg.c")
    for snippet in ("void pStage0(int n, int off)", "fu_code(OP_SEL_NEG)", "fu_code(OP_CLP)", "agu_base(MODE), VME_DEF_MODE, 0x400", "pStage0(cnt, k);", "pT1Store(o1, VME_BASE_BUFF0_WOFF, cnt);", "pT2Store(dst, VME_BASE_BUFF1_WOFF, cnt);"):
      self.assertIn(snippet, out)
    from vmegc import translate
    warnings = []
    warn_src = (
      "volatile Buffer a[4], b[4], o[4];\n.kernel w pipeline {\n"
      "  Transfer ta = { memory: a, count: 3 }; Transfer tb = { memory: b, count: 3 }; Transfer to = { memory: o, count: 3 }; Slot m;\n"
      "  .load { .transfer = ta; .scope = global; .offsets { .top0 = 0; } }\n  .load { .transfer = tb; .scope = global; .offsets { .top1 = 0; } }\n"
      "  .flow { .count = 3; m = (top0 * top1) >> 24; .slot = min(m, top0) + (top0 >> 31); }\n  .store { .transfer = to; .scope = global; }\n}\n@kernel w config | exec\nvoid f(void) {}\n"
    )
    translate(warn_src, find_blocks(warn_src), "t.vmeg.c", warnings=warnings)
    self.assertEqual([w[2] for w in warnings], ["shift by 31 on 24-bit VME value (bits above 23 are sign-extended or lost)"])
    with self.assertRaisesRegex(ValueError, "only supported on .load"):
      render(".kernel b pipeline { .load { .scope = spad; .offsets { .top0 = 0; } } .flow { .count = 3; .slot = top0 + 1; } .store { .scope = spad; } }\n", find_blocks(".kernel b pipeline { .load { .scope = spad; .offsets { .top0 = 0; } } .flow { .count = 3; .slot = top0 + 1; } .store { .scope = spad; } }\n"), "t.vmeg.c")

  def test_pipeline_fat_sel_cst_zer_nonzero_top0(self):
    import os, tempfile
    from vmee.run import array_table, run_emulation
    src = (
      "volatile Buffer p0[4] = {100, 200, 300, 400}, p1[4] = {1000, 16384, 8999, 9000}, oA[4], oB[4], oC[4];\n"
      ".kernel k pipeline {\n  Transfer i0 = { memory: p0, count: 3 }, i1 = { memory: p1, count: 3 };\n"
      "  Transfer tA = { memory: oA, count: 3 }, tB = { memory: oB, count: 3 }, tC = { memory: oC, count: 3 };\n"
      "  .load { .transfer = i0; .scope = global; .offsets { .top0 = 0; } }\n  .load { .transfer = i1; .scope = global; .offsets { .top1 = 0; } }\n"
      "  .flow { .count = 3; Slot c = top1 + -9000; Slot a = (c & 0x800000) ? 0x500 : 0; Slot b = (top0 & 4) ? 0x500 : 0; Slot d = (top0 & 4) ? 0 : 0x500; }\n"
      "  .store { .transfer = tA; .scope = global; .from = a; }\n  .store { .transfer = tB; .scope = global; .from = b; }\n  .store { .transfer = tC; .scope = global; .from = d; }\n}\n"
      "void f(void) { @emulate \"t\" { @kernel k config | exec {} } }\n"
    )
    with tempfile.TemporaryDirectory() as d:
      path = os.path.join(d, "t.trace")
      e = run_emulation(src, "t", trace_path=path, compat="fat")
      with open(path, encoding="utf-8") as f:
        t = {n: a for n, (a, _) in array_table(f.read()).items()}
      self.assertEqual([e.memory[t["oA"] + 4 * i] for i in range(4)], [0x500, 0, 0x500, 0])
      self.assertEqual([e.memory[t["oB"] + 4 * i] for i in range(4)], [0x500, 0, 0x500, 0])
      self.assertEqual([e.memory[t["oC"] + 4 * i] for i in range(4)], [0, 0x500, 0, 0x500])

  def test_pipeline_fat_min_max_and_shift(self):
    import os, tempfile
    from vmegc import translate
    from vmee.run import array_table, run_emulation
    a_vals = [-500, -1, 0, 1, 42, 1000, -12345, 77777]
    b_vals = [300, -5, 0, 2, -42, 999, -54321, 88888]
    src = (
      "volatile Buffer p0[8] = {-500, -1, 0, 1, 42, 1000, -12345, 77777}, p1[8] = {300, -5, 0, 2, -42, 999, -54321, 88888}, oMin[8], oMax[8], oMinS[8], oMaxS[8];\n"
      ".kernel k pipeline {\n  Transfer i0 = { memory: p0, count: 7 }, i1 = { memory: p1, count: 7 };\n"
      "  Transfer t0 = { memory: oMin, count: 7 }, t1 = { memory: oMax, count: 7 }, t2 = { memory: oMinS, count: 7 }, t3 = { memory: oMaxS, count: 7 };\n"
      "  .load { .transfer = i0; .scope = global; .offsets { .top0 = 0; } }\n  .load { .transfer = i1; .scope = global; .offsets { .top1 = 0; } }\n"
      "  .flow { .count = 7; Slot s0 = min(top0, top1); Slot s1 = max(top0, top1); Slot s2 = min(top0, top1) >> 3; Slot s3 = max(top0, top1) >> 2; }\n"
      "  .store { .transfer = t0; .scope = global; .from = s0; }\n  .store { .transfer = t1; .scope = global; .from = s1; }\n"
      "  .store { .transfer = t2; .scope = global; .from = s2; }\n  .store { .transfer = t3; .scope = global; .from = s3; }\n}\n"
      "void f(void) { @emulate \"t\" { @kernel k config | exec {} } }\n"
    )
    warnings = []
    out = translate(src, find_blocks(src), "t.vmeg.c", warnings=warnings, compat="fat")
    self.assertEqual(warnings, [])
    self.assertNotIn("fu_code(OP_ADD)", out)
    self.assertNotIn("fu_code(OP_SUB)", out)
    self.assertIn("fu_code(OP_ADD_OFA)", out)
    self.assertIn("fu_code(0x028)", out)
    with tempfile.TemporaryDirectory() as d:
      path = os.path.join(d, "t.trace")
      e = run_emulation(src, "t", trace_path=path, compat="fat")
      with open(path, encoding="utf-8") as f:
        t = {n: a for n, (a, _) in array_table(f.read()).items()}
      s24 = lambda x: (x & 0xffffff) - 0x1000000 if (x & 0x800000) else (x & 0xffffff)
      self.assertEqual([s24(e.memory[t["oMin"] + 4 * i]) for i in range(8)], [min(a, b) for a, b in zip(a_vals, b_vals)])
      self.assertEqual([s24(e.memory[t["oMax"] + 4 * i]) for i in range(8)], [max(a, b) for a, b in zip(a_vals, b_vals)])
      self.assertEqual([s24(e.memory[t["oMinS"] + 4 * i]) for i in range(8)], [min(a, b) >> 3 for a, b in zip(a_vals, b_vals)])
      self.assertEqual([s24(e.memory[t["oMaxS"] + 4 * i]) for i in range(8)], [max(a, b) >> 2 for a, b in zip(a_vals, b_vals)])

  def test_allocation_error_diagnostics(self):
    sched8 = {"count": 511, "inputs": ["TOP_0"], "output": 0, "passes": [{"pass_id": 0, "inputs": ["TOP_0"], "imports": [], "pes": [{"pe": 0, "export": 0}]}]}
    full_loads = [{"links": [(f"BASE_{b}", 1500, "", f"m{b}", False) for b in range(4)]}]
    with self.assertRaises(ValueError) as cm8:
      assign_flow_buffers(sched8, full_loads, kernel_name="myKern")
    m8 = str(cm8.exception)
    self.assertIn("pipeline kernel 'myKern' pass 0/1", m8)
    self.assertIn("more than 8 scratchpad half-buffers", m8)
    self.assertIn("reserved=[base0[0], base0[1]", m8)
    self.assertIn("hint:", m8)

    sched4 = {
      "count": 511, "inputs": ["TOP_0"], "output": 5,
      "passes": [
        {"pass_id": 0, "inputs": ["TOP_0"], "imports": [], "pes": [{"pe": i, "export": i} for i in range(4)]},
        {"pass_id": 1, "inputs": ["TOP_0"], "imports": [], "pes": [{"pe": 0, "export": 4}]},
        {"pass_id": 2, "inputs": [], "imports": [0, 1, 2, 3, 4], "pes": [{"pe": 0, "export": 5}]},
      ],
    }
    with self.assertRaises(ValueError) as cm4:
      assign_flow_buffers(sched4, [], kernel_name="bankKern")
    m4 = str(cm4.exception)
    self.assertIn("pipeline kernel 'bankKern' pass 1/3", m4)
    self.assertIn("4-bank same-pass read conflict in consumer pass [2]", m4)
    self.assertIn("live=[op0@base0[0]", m4)
    self.assertIn("hint:", m4)

  def test_mode_full_2048_codegen_shadow_overlap_and_validation(self):
    out = self.render_pipe("    .mode = full;\n    .slot = top0 + 1;", count=2047)
    fn = out.partition("void p() {")[2].partition("}")[0]
    self.assertIn("vme_pe0(agu_top(COUNT), VME_DEF_STEP, 0x7ff);", fn)
    self.assertIn("vme_pe0(agu_write(COUNT), VME_DEF_STEP, 0x7ff);", fn)
    self.assertIn("vme_icn(AGU_TOP, 0x55505550);", fn)
    self.assertIn("vme_icn(AGU_WRITE, 0x55505550);", fn)
    self.assertIn("pToutStore(out, VME_BASE_BUFF0_WOFF);", out)

    multi = self.render_pipe("    .mode = full;\n    .slot = ((top0 & 0xff) >> 1) + 1;\n" + "".join("    .slot = slot + 1;\n" for _ in range(8)), count=2047)
    mfn = multi.partition("void p() {")[2].partition("}")[0]
    self.assertEqual((mfn.count("  vmeLibStart();"), mfn.count("  _vmeLibStart();"), mfn.count("  vmeLibProcessAsync();"), mfn.count("  vmeLibFinishAsync();")), (1, 1, 2, 1))
    self.assertIn("pToutStore(out, VME_BASE_BUFF1_WOFF);", multi)

    with self.assertRaisesRegex(ValueError, "exceeds 1023 for .mode = split"):
      self.render_pipe("    .slot = top0 + 1;", count=1024)
    with self.assertRaisesRegex(ValueError, "must be 'split' or 'full'"):
      self.render_pipe("    .mode = bogus;\n    .slot = top0 + 1;", count=7)
    sched_full = {"count": 1500, "mode": "full", "inputs": ["TOP_0"], "output": 0, "passes": [{"pass_id": 0, "inputs": ["TOP_0"], "imports": [], "pes": [{"pe": 0, "export": 0}]}]}
    with self.assertRaisesRegex(ValueError, "exceed a 2048-word bank"):
      assign_flow_buffers(sched_full, [{"links": [("TOP_0", 1501, "600", "a", False)]}])
    full_loads = [{"links": [(f"BASE_{b}", 1500, "", f"m{b}", False) for b in range(4)]}]
    with self.assertRaisesRegex(ValueError, "more than 4 full scratchpad banks"):
      assign_flow_buffers(sched_full, full_loads)


if __name__ == "__main__":
  unittest.main()
