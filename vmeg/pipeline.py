from vmeg.expr import fold
from vmeg.kernel import ROUTING_NAMES, base_name, check_arguments, constant, emit_statement, generate_agu, new_pass_state, new_state, place, register_delta, resolve_idle_routing, resolve_var, source_ref, swen_mask, unrolled, warn
from vmeg.operations import FUNCTIONS, OPERATIONS, OPERATORS
from vmeg.parser import BUFFER_NAME, Parser, buffer_ref, parse_expr
from vmeg.pattern import ZERO, rebuild
from vmeg.scanner import tokens
from vmeg.selector import OPERATION_NODES, choose_opcode

PIPELINE_FORBIDDEN_KINDS = (("agus", "Agu"), ("stagings", "Staging"), ("transfers", "Transfer"))

PIPELINE_LEFT_SHIFT_OPS = {"<<": "shl_cst", "<<<": "shl_cst_u"}


def can_encode_k_shift(kind, op, round_flag=False):
  if op != ">>":
    return False
  specification = OPERATIONS[kind]
  return specification["k_shift"] and (not round_flag or specification["k_round"])


def make_shift_operation(source, op, amount, round_flag=False, sat_bits=None):
  if op in PIPELINE_LEFT_SHIFT_OPS:
    if round_flag:
      raise ValueError("round applies to right shift >>, not left shift")
    if not 0 <= amount <= 31:
      raise ValueError("the left shift must be 0 to 31")
    return {"kind": PIPELINE_LEFT_SHIFT_OPS[op], "source": source, "numbers": {"c": amount}, "sat": sat_bits}
  if op == ">>>":
    if round_flag:
      raise ValueError("round applies to >>, not >>>")
    if not 0 <= amount <= 31:
      raise ValueError("the logical right shift must be 0 to 31")
    return {"kind": "shr_cst_u", "source": source, "numbers": {"c": amount}, "sat": sat_bits}
  if op != ">>":
    raise ValueError(f"unsupported shift operator '{op}'")
  if not 0 <= amount <= 63:
    raise ValueError("the shift must be 0 to 63")
  if round_flag and (amount == 0 or amount > 23):
    return {"kind": "mul_cst", "source": source, "numbers": {"c": 1}, "sat": sat_bits, "shift": amount, "round": True}
  bias = (1 << (amount - 1)) if round_flag else 0
  return {"kind": "add_cst", "source": source, "numbers": {"c": bias}, "sat": sat_bits, "shift": amount}


def check_flow_var(name, state, line):
  array_kind = state["arrays"].get(name, {}).get("kind")
  for store, kind in PIPELINE_FORBIDDEN_KINDS:
    if name in state[store] or array_kind == kind:
      article = "an" if kind[0] in "AEIOU" else "a"
      raise ValueError(f"line {line}: '{name}' is {article} {kind} variable and cannot be used in .flow")


def resolve_flow_expr(expr, slots, cursor, inputs, state, line):
  kind = expr[0]
  if kind in ("num", "param"):
    return expr
  if kind in ("name", "index"):
    name = expr[1]
    if kind == "name" and name == "slot":
      if cursor is None:
        raise ValueError(f"line {line}: 'slot' is read before any .slot assignment")
      return cursor
    if kind == "name" and name in param_names(state):
      return ("param", name)
    check_flow_var(name, state, line)
    ref = source_ref(expr, slots, 3, "Slot")
    if isinstance(ref, tuple):
      return ref
    if isinstance(ref, str):
      inputs.add(ref)
      return ("name", ref.lower().replace("_", ""))
    if kind == "name" and BUFFER_NAME.match(name):
      raise ValueError(f"line {line}: {name} is out of range (top0 to top3, base0 to base3)")
    raise ValueError(f"line {line}: unknown {'array' if kind == 'index' else 'variable'} '{name}' in .flow")
  return rebuild(expr, lambda child: resolve_flow_expr(child, slots, cursor, inputs, state, line))


def flow_step(target, expr, ctx, state, line):
  resolved = resolve_flow_expr(fold(expr, ctx["env"]), state["slots"], ctx["cursor"], ctx["inputs"], state, line)
  ref = ("pipe_ref", len(ctx["steps"]))
  ctx["steps"].append({"id": ref[1], "target": target, "expr": resolved, "line": line})
  return ref


def param_names(state):
  return {name for _, name in (state.get("params") or ())}


def expr_uses_only(expr, allowed):
  kind = expr[0]
  if kind == "num":
    return True
  if kind == "name":
    return expr[1] in allowed
  if kind in ("neg", "not"):
    return expr_uses_only(expr[1], allowed)
  if kind in ("bin", "cond"):
    return all(expr_uses_only(c, allowed) for c in (expr[2:4] if kind == "bin" else expr[1:4]))
  return False


def apply_flow_statement(stmt, ctx, state):
  kind, line = stmt[0], stmt[-1]
  if kind in ("int", "elemset", "slotdecl"):
    emit_statement(stmt, ctx["env"], [], state)
  elif kind == "flowmode":
    if ctx["mode"] is not None:
      raise ValueError(f"line {line}: duplicate .mode in .flow")
    val = stmt[1]
    if val[0] != "name" or val[1] not in ("split", "full"):
      raise ValueError(f"line {line}: .mode in .flow must be 'split' or 'full'")
    ctx["mode"] = val[1]
  elif kind == "flowcount":
    if ctx["count"] is not None:
      raise ValueError(f"line {line}: duplicate .count in .flow")
    val = fold(stmt[1], ctx["env"])
    if val[0] == "num":
      if not 0 <= val[1] <= 2047:
        raise ValueError(f"line {line}: .count in .flow must be a number from 0 to 2047")
      ctx["count"] = val[1]
    elif expr_uses_only(val, param_names(state)):
      ctx["count"] = val
    else:
      raise ValueError(f"line {line}: .count in .flow must be a number from 0 to 2047")
  elif kind == "slotset":
    key = resolve_var(stmt[1], ctx["env"], state)
    if key not in state["slots"]:
      raise ValueError(f"line {line}: unknown Slot variable '{base_name(stmt[1])}'")
    if state["slots"][key] is not None:
      raise ValueError(f"line {line}: the Slot variable '{key}' is already set")
    state["slots"][key] = flow_step(key, stmt[2], ctx, state, line)
  elif kind == "flowslot":
    ctx["cursor"] = flow_step(None, stmt[1], ctx, state, line)


def expand_flow(state, env):
  if state["flow"] is None:
    raise ValueError("pipeline kernel needs a .flow block")
  ctx = {"count": None, "mode": None, "cursor": None, "steps": [], "inputs": set(), "env": dict(env)}
  queue = list(state["flow"][1])
  while queue:
    stmt = queue.pop(0)
    if stmt[0] == "for":
      queue[:0] = unrolled(stmt, ctx["env"])
      continue
    apply_flow_statement(stmt, ctx, state)
  mode = ctx["mode"] or "split"
  max_count = 2047 if mode == "full" else 1023
  if isinstance(ctx["count"], int) and not 0 <= ctx["count"] <= max_count:
    raise ValueError(f"line {state['flow'][-1]}: .count in .flow ({ctx['count']}) exceeds {max_count} for .mode = {mode}")
  named = [s["from"] for s in state.get("stores", ()) if s.get("auto_store") and s.get("from") is not None]
  if ctx["count"] is None or (ctx["cursor"] is None and not named):
    raise ValueError(f"line {state['flow'][-1]}: .flow needs .count and at least one .slot assignment")
  outputs = {} if ctx["cursor"] is None else {None: ctx["cursor"][1]}
  for name in named:
    if state["slots"].get(name) is None:
      raise ValueError(f"line {state['flow'][-1]}: unknown Slot '{name}' in .store .from")
    outputs[name] = state["slots"][name][1]
  return {"count": ctx["count"], "mode": mode, "steps": ctx["steps"], "inputs": sorted(ctx["inputs"]), "output": outputs.get(None), "outputs": outputs}


def emit_pipeline_op(ops, operation):
  ops.append(dict(operation, id=len(ops)))
  return ("op_ref", len(ops) - 1)


def flow_operand(expr, ops, slot_refs, compat, lower):
  kind = expr[0]
  if kind == "op_ref":
    return expr
  if kind == "pipe_ref":
    return slot_refs[expr[1]]
  if kind == "name":
    return buffer_ref(expr, 3)
  if kind in ("num", "param"):
    val = expr if kind == "param" else expr[1]
    return emit_pipeline_op(ops, {"kind": "cst", "source": None, "numbers": {"c": val}, "sat": None})
  return lower(expr, ops, slot_refs, compat)


def build_table_op(kind, bound, ops, slot_refs, compat, lower, label=None):
  spec = OPERATIONS[kind]
  args = [bound[name] for name, _ in spec["arguments"]]
  shift_arg = spec.get("shift")
  numbers = {arg: (val if val[0] == "param" and arg != shift_arg else constant(val, f"{label or kind} {arg}")) for (arg, role), val in zip(spec["arguments"], args) if role == "number"}
  given = [val for (_, role), val in zip(spec["arguments"], args) if role != "number"]
  if len(spec["operands"]) == 2:
    operands = {slot: flow_operand(val, ops, slot_refs, compat, lower) for slot, val in zip(spec["operands"], given)}
  else:
    operands = {"source": flow_operand(given[0], ops, slot_refs, compat, lower) if given else None}
  op = {"kind": kind, **operands, "numbers": numbers, "sat": None}
  if "shift" in spec:
    if not 0 <= numbers[spec["shift"]] <= 63:
      raise ValueError("the shift must be 0 to 63")
    op["shift"] = numbers[spec["shift"]]
  return emit_pipeline_op(ops, op)


def unwrap_round(expr):
  if expr[0] == "call" and expr[1] == "round":
    if len(expr[2]) != 1:
      raise ValueError("round takes 1 argument (value)")
    inner = expr[2][0]
    if inner[0] == "call" and inner[1] == "round":
      raise ValueError("an operation takes only one round")
    return inner, True
  if expr[0] == "call" and expr[1] == "sat" and len(expr[2]) == 2 and expr[2][0][0] == "call" and expr[2][0][1] == "round":
    inner, round_flag = unwrap_round(expr[2][0])
    return ("call", "sat", [inner, expr[2][1]]), round_flag
  return expr, False


def apply_sat_op(expr, ops, slot_refs, compat, lower):
  if len(expr[2]) != 2:
    raise ValueError("sat takes 2 arguments (value, bits)")
  bits = constant(expr[2][1], "sat bits")
  if not 0 <= bits <= 31:
    raise ValueError("sat bits out of range (0 to 31)")
  inner = expr[2][0]
  ref = flow_operand(inner, ops, slot_refs, compat, lower)
  if inner[0] in ("name", "pipe_ref") or ops[ref[1]]["sat"] is not None:
    return emit_pipeline_op(ops, {"kind": "pass", "source": ref, "numbers": {}, "sat": bits})
  ops[ref[1]]["sat"] = bits
  return ref


def compile_shift_op(expr, ops, slot_refs, compat, lower, round_flag=False):
  _, op, left, right = expr
  left, inner_round = unwrap_round(left)
  if round_flag and inner_round:
    raise ValueError("an operation takes only one round")
  round_flag = round_flag or inner_round
  if right[0] != "num":
    if round_flag:
      raise ValueError("the shift must be a number")
    return None
  amount = right[1]
  if op == ">>" and left[0] not in ("name", "pipe_ref", "num"):
    if not 0 <= amount <= 63:
      raise ValueError("the shift must be 0 to 63")
    src = lower(left, ops, slot_refs, compat)
    target = ops[src[1]]
    if target.get("shift") is None and can_encode_k_shift(target["kind"], op, round_flag):
      target["shift"] = amount
      if round_flag:
        target["round"] = True
      return src
  else:
    src = flow_operand(left, ops, slot_refs, compat, lower)
  return emit_pipeline_op(ops, make_shift_operation(src, op, amount, round_flag))


def lower_child_op(expr, ops, slot_refs, compat, lower):
  return lower(expr, ops, slot_refs, compat) if expr[0] in OPERATION_NODES else expr


def unpack_cond(expr, ops, slot_refs, compat, lower):
  cond, arm_t, arm_f = expr[1], expr[2], expr[3]
  if cond[0] == "bin" and cond[1] == "&" and cond[3][0] == "num":
    f_expr, mask = cond[2], cond[3]
    f_ref = lower_child_op(f_expr, ops, slot_refs, compat, lower)
    if arm_t == ("neg", arm_f) or arm_f == ("neg", arm_t):
      neg_t = arm_t == ("neg", arm_f)
      base = arm_f if neg_t else arm_t
      ref = f_ref if base == f_expr else lower_child_op(base, ops, slot_refs, compat, lower)
      return ("cond", ("bin", "&", f_ref, mask), ("neg", ref) if neg_t else ref, ref if neg_t else ("neg", ref))
    if arm_t[0] == "bin" and arm_f[0] == "bin" and arm_t[1] in ("+", "-") and arm_f[1] in ("+", "-") and arm_t[2] == arm_f[2] == f_expr:
      return ("cond", ("bin", "&", f_ref, mask), ("bin", arm_t[1], f_ref, arm_t[3]), ("bin", arm_f[1], f_ref, arm_f[3]))
    t_val = f_ref if arm_t == f_expr else lower_child_op(arm_t, ops, slot_refs, compat, lower)
    f_val = f_ref if arm_f == f_expr else lower_child_op(arm_f, ops, slot_refs, compat, lower)
    return ("cond", ("bin", "&", f_ref, mask), t_val, f_val)
  return rebuild(expr, lambda child: lower_child_op(child, ops, slot_refs, compat, lower))


def unpack_compound(expr, ops, slot_refs, compat, lower):
  if expr[0] == "not" and expr[1][0] == "bin" and expr[1][1] in ("&", "|", "^"):
    op, left, right = expr[1][1], expr[1][2], expr[1][3]
    return ("not", ("bin", op, lower_child_op(left, ops, slot_refs, compat, lower), lower_child_op(right, ops, slot_refs, compat, lower)))
  if expr[0] == "cond":
    return unpack_cond(expr, ops, slot_refs, compat, lower)
  return rebuild(expr, lambda child: lower_child_op(child, ops, slot_refs, compat, lower))


def lower_flow_call(expr, ops, slot_refs, compat, lower):
  name, args = expr[1], expr[2]
  if name == "sat":
    return apply_sat_op(expr, ops, slot_refs, compat, lower)
  if name == "round":
    if len(args) != 1:
      raise ValueError("round takes 1 argument (value)")
    inner = args[0]
    if inner[0] == "call" and inner[1] == "round":
      raise ValueError("an operation takes only one round")
    if inner[0] == "bin" and inner[1] in (">>", "<<", ">>>", "<<<"):
      return compile_shift_op(inner, ops, slot_refs, compat, lower, round_flag=True)
    ref = flow_operand(inner, ops, slot_refs, compat, lower)
    if inner[0] in ("name", "pipe_ref"):
      ref = emit_pipeline_op(ops, {"kind": "pass", "source": ref, "numbers": {}, "sat": None})
    if OPERATIONS[ops[ref[1]]["kind"]]["k_round"]:
      ops[ref[1]]["round"] = True
    return ref
  if name == "abs":
    if len(args) != 1:
      raise ValueError("abs takes 1 argument (value)")
    if args[0][0] == "num":
      return build_table_op("cst", {"c": ("num", abs(args[0][1]))}, ops, slot_refs, compat, lower, label="abs")
    ref = lower_child_op(args[0], ops, slot_refs, compat, lower)
    return build_table_op("sel_neg", {"f": ref, "x": ref, "a": ("num", 0x800000)}, ops, slot_refs, compat, lower, label="abs")
  if name in ("min", "max"):
    if len(args) != 2:
      raise ValueError(f"{name} takes 2 arguments (a, b)")
    a, b = args
    if a[0] == "num" and b[0] == "num":
      return build_table_op("cst", {"c": ("num", min(a[1], b[1]) if name == "min" else max(a[1], b[1]))}, ops, slot_refs, compat, lower, label=name)
    if a[0] in ("num", "param") or b[0] in ("num", "param"):
      x, c = (b, a) if a[0] in ("num", "param") else (a, b)
      lo, hi = (("num", -0x800000), c) if name == "min" else (c, ("num", 0x7fffff))
      return build_table_op("clamp", {"x": x, "low": lo, "high": hi}, ops, slot_refs, compat, lower, label=name)
    ra, rb = lower_child_op(a, ops, slot_refs, compat, lower), lower_child_op(b, ops, slot_refs, compat, lower)
    diff = build_table_op("sub", {"a": ra, "b": rb}, ops, slot_refs, compat, lower, label=name)
    lo, hi = (("num", -0x800000), ("num", 0)) if name == "min" else (("num", 0), ("num", 0x7fffff))
    clamped = build_table_op("clamp", {"x": diff, "low": lo, "high": hi}, ops, slot_refs, compat, lower, label=name)
    return build_table_op("add", {"a": rb, "b": clamped}, ops, slot_refs, compat, lower, label=name)
  if name in FUNCTIONS:
    check_arguments(name, args)
    kind = FUNCTIONS[name]
    bound = {arg: val for (arg, _), val in zip(OPERATIONS[kind]["arguments"], args)}
    return build_table_op(kind, bound, ops, slot_refs, compat, lower, label=name)
  raise ValueError(f"unknown operation '{name}' ({', '.join(['sat', 'round', 'abs', 'min', 'max', *FUNCTIONS])})")


def lower_flow_expr(expr, ops, slot_refs, compat):
  kind = expr[0]
  if kind in ("op_ref", "pipe_ref", "name", "num", "param"):
    ref = flow_operand(expr, ops, slot_refs, compat, lower_flow_expr)
    return emit_pipeline_op(ops, {"kind": "pass", "source": ref, "numbers": {}, "sat": None}) if kind == "name" else ref
  if kind == "call":
    return lower_flow_call(expr, ops, slot_refs, compat, lower_flow_expr)
  if kind == "bin":
    shifted = compile_shift_op(expr, ops, slot_refs, compat, lower_flow_expr) if expr[1] in (">>", "<<", ">>>", "<<<") else None
    if shifted is not None:
      return shifted
    if expr[1] not in OPERATORS:
      raise ValueError(f"unsupported operator '{expr[1]}' ({', '.join(OPERATORS)})")
  if compat == "fat" and kind == "cond" and expr[1][0] == "bin" and expr[1][1] == "&" and expr[1][3][0] in ("num", "param"):
    arm_t, arm_f = expr[2], expr[3]
    if (arm_t == ZERO and arm_f[0] in ("num", "param")) or (arm_f == ZERO and arm_t[0] in ("num", "param")):
      f_ref = lower_child_op(expr[1][2], ops, slot_refs, compat, lower_flow_expr)
      zero = emit_pipeline_op(ops, {"kind": "cst", "source": None, "numbers": {"c": 0}, "sat": None})
      sel = "sel_cst_ofb" if arm_t == ZERO else "sel_cst"
      cst = arm_f if arm_t == ZERO else arm_t
      return build_table_op(sel, {"f": f_ref, "x": zero, "a": expr[1][3], "b": cst}, ops, slot_refs, compat, lower_flow_expr)
  found = choose_opcode(expr, compat)
  if found is None and kind == "neg":
    return lower_flow_expr(("bin", "-", ("num", 0), expr[1]), ops, slot_refs, compat)
  if found is None:
    found = choose_opcode(unpack_compound(expr, ops, slot_refs, compat, lower_flow_expr), compat)
  if found is None:
    raise ValueError("no opcode covers this expression")
  return build_table_op(found[0], found[1], ops, slot_refs, compat, lower_flow_expr)


def flatten_flow(flow, compat=None):
  ops, slot_refs = [], {}
  for step in flow["steps"]:
    start = len(ops)
    ref = lower_flow_expr(step["expr"], ops, slot_refs, compat)
    for op in ops[start:]:
      op.update(line=step["line"], step=step["id"])
    if step["target"] is not None:
      ops[ref[1]].setdefault("target", step["target"])
    slot_refs[step["id"]] = ref
  out_src = flow.get("outputs") or {None: flow["output"]}
  outputs = {k: slot_refs[v][1] for k, v in out_src.items() if v is not None}
  return {"count": flow["count"], "mode": flow.get("mode", "split"), "inputs": flow["inputs"], "operations": ops, "output": outputs.get(None), "outputs": outputs, "slot_outputs": slot_refs}


def op_refs(op):
  keys = ("front", "back") if len(OPERATIONS[op["kind"]]["operands"]) == 2 else ("source",)
  return [(key, op[key]) for key in keys if op.get(key) is not None]


def find_free_pe(op, pes):
  if OPERATIONS[op["kind"]]["units"] == "any":
    deps = {ref[1] for _, ref in op_refs(op) if isinstance(ref, tuple)}
    for match_producer in (True, False):
      for pe in pes:
        if pe["secondary"] is None and (not match_producer or pe["primary"]["id"] in deps):
          return pe, "secondary"
  if len(pes) < 4:
    pe = {"primary": None, "secondary": None}
    pes.append(pe)
    return pe, "primary"
  return None


def place_in_pass(op, pes, in_pass):
  depths = [0 if isinstance(ref, str) or ref[1] not in in_pass else in_pass[ref[1]] for _, ref in op_refs(op)]
  slot = find_free_pe(op, pes)
  if slot is None:
    return False
  pe, unit = slot
  depth = max(depths, default=0) + 1
  placed = dict(op, depth=depth)
  pe[unit] = placed
  in_pass[placed["id"]] = depth
  return True


def try_place_with_delays(op, pes, in_pass, next_id):
  saved_pes, saved_in, saved_next = [dict(pe) for pe in pes], dict(in_pass), next_id[0]
  refs = op_refs(op)
  chain = []
  placed = dict(op)
  if len(refs) == 2:
    (k0, r0), (k1, r1) = refs
    d0 = 0 if isinstance(r0, str) or r0[1] not in in_pass else in_pass[r0[1]]
    d1 = 0 if isinstance(r1, str) or r1[1] not in in_pass else in_pass[r1[1]]
    low_key, cur, low_d, high_d = (k0, r0, d0, d1) if d0 < d1 else (k1, r1, d1, d0)
    for _ in range(high_d - low_d):
      delay = {"id": next_id[0], "kind": "pass", "source": cur, "numbers": {}, "sat": None, "delay": True}
      next_id[0] += 1
      chain.append(delay)
      cur = ("op_ref", delay["id"])
    placed[low_key] = cur
  chain.append(placed)
  if all(place_in_pass(item, pes, in_pass) for item in chain):
    return True
  pes[:], next_id[0] = saved_pes, saved_next
  in_pass.clear()
  in_pass.update(saved_in)
  return False


def live_exports(pes, out_id, pending, ops_map):
  needed = {out_id} if isinstance(out_id, int) else set(out_id)
  for pid in pending:
    needed.update(ref[1] for _, ref in op_refs(ops_map[pid]) if isinstance(ref, tuple))
  return {op["id"] for pe in pes for op in (pe["primary"], pe["secondary"]) if op is not None and op["id"] in needed}


def evict_pass_ops(root_id, pes, ops_map):
  dead = {root_id}
  changed = True
  while changed:
    changed = False
    live = [op for pe in pes for op in (pe["primary"], pe["secondary"]) if op is not None and op["id"] not in dead]
    used = {ref[1] for op in live for _, ref in op_refs(op) if isinstance(ref, tuple)}
    for op in live:
      deps = [ref[1] for _, ref in op_refs(op) if isinstance(ref, tuple)]
      if any(d in dead for d in deps) or (op.get("delay") and op["id"] not in used):
        dead.add(op["id"])
        changed = True
  kept = []
  for pe in pes:
    pri = None if pe["primary"]["id"] in dead else pe["primary"]
    sec = None if pe["secondary"] is None or pe["secondary"]["id"] in dead else pe["secondary"]
    if pri is None and sec is not None:
      pri, sec = sec, None
    if pri is not None:
      kept.append({"primary": pri, "secondary": sec})
  pes[:] = kept
  return [oid for oid in dead if oid in ops_map]


def finalize_flow_pass(pes, out_id, pending, ops_map, pass_id):
  while True:
    exports = live_exports(pes, out_id, pending, ops_map)
    conflict = next((pe for pe in pes if pe["secondary"] is not None and pe["primary"]["id"] in exports and pe["secondary"]["id"] in exports), None)
    if conflict is None:
      break
    if len(pes) < 4:
      pes.append({"primary": conflict["secondary"], "secondary": None})
      conflict["secondary"] = None
    else:
      pending[:] = sorted([*pending, *evict_pass_ops(conflict["secondary"]["id"], pes, ops_map)])
  exports = live_exports(pes, out_id, pending, ops_map)
  pass_ops, pass_exports, imports, inputs = [], [], set(), set()
  for idx, pe in enumerate(pes):
    pe["pe"] = idx
    pe["output_unit"] = next((u for u in ("primary", "secondary") if pe[u] is not None and pe[u]["id"] in exports), None)
    pe["export"] = pe[pe["output_unit"]]["id"] if pe["output_unit"] else None
    if pe["export"] is not None:
      pass_exports.append(pe["export"])
    for unit in ("primary", "secondary"):
      op = pe[unit]
      if op is not None:
        op.update({"pass": pass_id, "pe": idx, "unit": unit})
        pass_ops.append(op)
  pass_ids = {op["id"] for op in pass_ops}
  for op in pass_ops:
    for _, ref in op_refs(op):
      (imports if isinstance(ref, tuple) else inputs).add(ref[1] if isinstance(ref, tuple) else ref)
  return {"pass_id": pass_id, "pes": pes, "operations": pass_ops, "exports": pass_exports, "imports": sorted(imports - pass_ids), "inputs": sorted(inputs)}


def _op_base_reads(op, in_pass):
  return {ref for _, ref in op_refs(op) if (isinstance(ref, tuple) and ref[1] not in in_pass) or (isinstance(ref, str) and ref.startswith("BASE_"))}


def schedule_flow(flow):
  ops_map = {op["id"]: op for op in flow["operations"]}
  pending = [op["id"] for op in flow["operations"]]
  outputs = flow.get("outputs") or {None: flow["output"]}
  out_ids = {oid for oid in outputs.values() if oid is not None}
  pass_of, passes, next_id = {}, [], [len(flow["operations"])]
  while pending:
    pes, in_pass, pass_reads, next_pending = [], {}, set(), []
    for pid in pending:
      op = ops_map[pid]
      deps = [ref[1] for _, ref in op_refs(op) if isinstance(ref, tuple)]
      if not all(d in pass_of or d in in_pass for d in deps):
        next_pending.append(pid)
        continue
      new_reads = pass_reads | _op_base_reads(op, in_pass)
      if (pes and len(new_reads) > 4) or not try_place_with_delays(op, pes, in_pass, next_id):
        next_pending.append(pid)
      else:
        pass_reads = new_reads
    rec = finalize_flow_pass(pes, out_ids, next_pending, ops_map, len(passes))
    for op in rec["operations"]:
      if op["id"] in ops_map:
        pass_of[op["id"]] = rec["pass_id"]
    passes.append(rec)
    pending = next_pending
  op_lines = {op["id"]: op.get("line") for op in flow["operations"]}
  return {"count": flow["count"], "mode": flow.get("mode", "split"), "inputs": flow["inputs"], "output": flow["output"], "outputs": outputs, "passes": passes, "op_lines": op_lines}


def load_reservations(loads, full=False):
  reserved, offsets = set(), {}
  for record in loads or ():
    for slot, words, off_text, _, _ in record.get("links", ()):
      if "_" not in slot:
        continue
      try:
        off = 0 if off_text == "" else int(off_text, 0)
      except ValueError:
        off = None
      bank = int(slot.split("_")[1])
      if slot.startswith("BASE_"):
        if full or off is None:
          reserved.update(((bank, 0), (bank, 1)))
        else:
          if off < 1024:
            reserved.add((bank, 0))
          if off >= 1024 or (isinstance(words, int) and off + words > 1024):
            reserved.add((bank, 1))
      offsets[slot] = (0 if off_text == "" else (off if off is not None else off_text), 0 if full else (1 if off is not None and off >= 1024 else 0))
  return offsets, reserved


def export_lifetimes(passes, out_id):
  out_ids = {out_id} if isinstance(out_id, int) else set(out_id)
  consumers, last_use, base_reads = {}, {oid: len(passes) - 1 for oid in out_ids}, []
  for p, rec in enumerate(passes):
    base_reads.append({int(r.split("_")[1]) for r in rec["inputs"] if r.startswith("BASE_")})
    for imp in rec["imports"]:
      consumers.setdefault(imp, []).append(p)
      last_use[imp] = max(last_use.get(imp, -1), p)
  return consumers, last_use, base_reads


def slot_free(bank, half, op_id, p, used_banks, busy, consumers, base_reads, passes, alloc):
  if bank in used_banks or busy.get((bank, half), -1) >= p:
    return False
  for q in consumers.get(op_id, ()):
    if bank in base_reads[q] or any(alloc[imp][0] == bank for imp in passes[q]["imports"] if imp in alloc and imp != op_id):
      return False
  return True


def _alloc_error(kernel_name, p, total_passes, op_id, reserved, used_banks, busy, last_use, consumers, base_reads, passes, alloc, outputs, op_lines, full=False):
  rev_out = {oid: name for name, oid in outputs.items() if name is not None}
  def label(oid):
    ln = op_lines.get(oid)
    base = rev_out.get(oid, f"op{oid}")
    return f"{base}:L{ln}" if ln else base
  halves = (0,) if full else (0, 1)
  free_h = [(b, h) for b in range(4) for h in halves if busy.get((b, h), -1) < p]
  usable = [(b, h) for b, h in free_h if b not in used_banks]
  if not free_h:
    cause = "more than 4 full scratchpad banks across passes" if full else "more than 8 scratchpad half-buffers across passes"
    hint = "reduce live Slots across passes, inline cheap input ops, or split into 2 kernels"
  elif not usable:
    cause = "4-bank same-pass write conflict (all 4 base banks written in this pass)"
    hint = "reduce parallel exported Slots in this pass"
  else:
    q_list = [q for q in consumers.get(op_id, ()) if all(b in base_reads[q] or any(alloc[imp][0] == b for imp in passes[q]["imports"] if imp in alloc and imp != op_id) for b, _ in usable)]
    cause = f"4-bank same-pass read conflict in consumer pass {q_list} ({len(usable)} free half-buffers blocked by bank reads)"
    hint = "reduce simultaneous live Slots or base .load banks read in the same pass"
  res_s = ", ".join(f"base{b}[{h}]" for b, h in sorted(reserved)) or "none"
  live_s = ", ".join(f"{label(oid)}@base{b}[{h}]" for oid, (b, h) in sorted(alloc.items()) if last_use.get(oid, -1) >= p) or "none"
  kpref = f"pipeline kernel '{kernel_name}'" if kernel_name else "pipeline kernel"
  return f"{kpref} pass {p}/{total_passes} ({label(op_id)}): {cause} | reserved=[{res_s}] live=[{live_s}] | hint: {hint}"


def assign_flow_buffers(schedule, loads=None, kernel_name=""):
  count, passes = schedule["count"], schedule["passes"]
  full = schedule.get("mode") == "full"
  max_count = 2047 if full else 1023
  outputs = schedule.get("outputs") or {None: schedule["output"]}
  out_ids = {oid for oid in outputs.values() if oid is not None}
  if isinstance(count, int) and not 0 <= count <= max_count:
    raise ValueError(f"pipeline flow count must be 0 to {max_count} (max {max_count + 1} words)")
  load_offsets, reserved = load_reservations(loads, full=full)
  for name in schedule["inputs"]:
    off, _ = load_offsets.get(name, (0, 0))
    if isinstance(off, int) and (off < 0 or off >= 2048 or (isinstance(count, int) and (off + count + 1 > 2048 if full else (off & 1023) + count + 1 > 1024))):
      span = "2048-word bank" if full else "1024-word half"
      raise ValueError(f"{name.lower()}: .load offset {off} and flow count {count} exceed a {span}")
  consumers, last_use, base_reads = export_lifetimes(passes, out_ids)
  busy, alloc, out_passes = {slot: len(passes) for slot in reserved}, {}, []
  for p, rec in enumerate(passes):
    pref, used_banks, exports_alloc = p & 1, set(), {}
    half_order = (0,) if full else (pref, 1 - pref)
    own = {pe_rec["pe"] for pe_rec in rec["pes"] if pe_rec["export"] is not None}
    for pe_rec in rec["pes"]:
      pe, op_id = pe_rec["pe"], pe_rec["export"]
      if op_id is None:
        continue
      banks = [pe] + [b for b in range(4) if b != pe and b not in own] + [b for b in range(4) if b != pe and b in own]
      chosen = next(((b, h) for b in banks for h in half_order if slot_free(b, h, op_id, p, used_banks, busy, consumers, base_reads, passes, alloc)), None)
      if chosen is None:
        raise ValueError(_alloc_error(kernel_name, p, len(passes), op_id, reserved, used_banks, busy, last_use, consumers, base_reads, passes, alloc, outputs, schedule.get("op_lines") or {}, full=full))
      alloc[op_id] = chosen
      used_banks.add(chosen[0])
      busy[chosen] = last_use.get(op_id, p)
      if full:
        busy[(chosen[0], 1)] = last_use.get(op_id, p)
      exports_alloc[pe] = {"op": op_id, "bank": chosen[0], "half": chosen[1]}
    out_passes.append(dict(rec, full=full, exports_alloc=exports_alloc, extended_write=any(info["bank"] != pe for pe, info in exports_alloc.items())))
  out_buffers = {k: alloc[oid] for k, oid in outputs.items() if oid is not None}
  return {"count": count, "mode": "full" if full else "split", "inputs": schedule["inputs"], "output": schedule["output"], "output_buffer": out_buffers.get(None), "output_buffers": out_buffers, "alloc": alloc, "load_offsets": load_offsets, "passes": out_passes}


def emit_pipeline_read_agu(slot, bank, off, half, count, ps, line, full=False):
  count_ast = ("num", count) if isinstance(count, int) else count
  params = [("count", count_ast)]
  if off:
    offset_ast = ("num", off) if isinstance(off, int) else parse_expr(Parser(off, list(tokens(off)), len(off)))
    params.append(("offset", offset_ast))
  ps["routing"][slot][bank] = bank
  ps["routing_bound"][slot].add(bank)
  if ps["bank_halves"] is None:
    ps["bank_halves"] = {}
  ps["bank_halves"][(slot, bank)] = (0, 1) if full else (half,)
  ps["lines"].extend(generate_agu(("target", ("num", bank), slot), ("params", params), {}, ps, len(ps["lines"]), line, 4))


def emit_pipeline_agus(pass_rec, alloc, load_offsets, count, ps, line=1):
  full = pass_rec.get("full", False)
  for name in sorted(r for r in pass_rec["inputs"] if r.startswith("TOP_")):
    bank = int(name.split("_")[1])
    off, half = load_offsets.get(name, (0, 0))
    emit_pipeline_read_agu("top", bank, off, half, count, ps, line, full=full)
  base_reads = {int(r.split("_")[1]): load_offsets.get(r, (0, 0)) for r in pass_rec["inputs"] if r.startswith("BASE_")}
  for imp in pass_rec["imports"]:
    bank, half = alloc[imp]
    base_reads[bank] = (0x400 if half else 0, half)
  for bank, (off, half) in sorted(base_reads.items()):
    emit_pipeline_read_agu("base", bank, off, half, count, ps, line, full=full)
  for pe_rec in pass_rec["pes"]:
    if pe_rec["export"] is None:
      continue
    pe = pe_rec["pe"]
    info = pass_rec["exports_alloc"][pe]
    op = pe_rec[pe_rec["output_unit"]]
    off = (info["bank"] * 2048 if pass_rec["extended_write"] else 0) + (0x400 if info["half"] else 0)
    count_ast = ("num", count) if isinstance(count, int) else count
    params = [("count", count_ast)] + ([("offset", ("num", off))] if off else []) + [("cyc", ("num", 3 + 3 * op["depth"]))]
    ps["lines"].extend(generate_agu(("target", ("num", pe), "write"), ("params", params), {}, ps, len(ps["lines"]), line, 4))


def pipeline_physical_op(op, in_pass_loc, alloc):
  resolved = dict(op)
  for key in ("front", "back", "source"):
    ref = resolved.get(key)
    if isinstance(ref, tuple):
      oid = ref[1]
      if oid in in_pass_loc:
        dpe, dunit = in_pass_loc[oid]
        resolved[key] = f"STAGING_{dpe if dunit == 'primary' else 4 + dpe}"
      else:
        resolved[key] = f"BASE_{alloc[oid][0]}"
  return resolved


def pipeline_fullrange_write(exports_alloc, full=False):
  writers = {info["bank"]: (pe, info["half"]) for pe, info in exports_alloc.items()}
  idle = min(set(range(4)) - {pe for pe, _ in writers.values()}, default=0)
  low, high = [], []
  for bank in range(4):
    if bank not in writers:
      low.append(12 | idle)
      high.append(idle if bank == 0 else (12 | idle))
    else:
      pe, half = writers[bank]
      if full:
        low.append(8 | pe)
        high.append(pe if bank == 0 else (8 | pe))
      else:
        low.append((8 | pe) if half == 0 else (12 | pe))
        high.append(pe if bank == 0 else ((12 | pe) if half == 0 else (8 | pe)))
  return low + high


def emit_pipeline_modifier(pass_rec, ps):
  mod_a = pass_rec.get("modA", 0)
  mod_b = pass_rec.get("modB", 0)
  mod_c = pass_rec.get("modC", 0)
  for name, val in (("A", mod_a), ("B", mod_b), ("C", mod_c)):
    if val:
      ps["lines"].append(f"vme_mod({name}, 0x{val:08x});")


def build_pipeline_pass(pass_rec, alloc, load_offsets, count, state=None, line=1):
  root = new_state(pipeline=True) if state is None else state
  ps = new_pass_state(0)
  ps["bank_halves"] = {}
  in_loc = {op["id"]: (op["pe"], op["unit"]) for op in pass_rec["operations"]}
  for pe_rec in pass_rec["pes"]:
    pe = pe_rec["pe"]
    ops = [pipeline_physical_op(op, in_loc, alloc) for op in (pe_rec["primary"], pe_rec["secondary"]) if op is not None]
    place(root, ps["lines"], pe, ops, ops[-1].get("line", line), ps)
    if pe_rec["output_unit"] == "secondary":
      ps["secondary"].add(pe)
  emit_pipeline_agus(pass_rec, alloc, load_offsets, count, ps, line)
  if pass_rec["extended_write"]:
    ps["routing"]["write"] = pipeline_fullrange_write(pass_rec["exports_alloc"], full=pass_rec.get("full", False))
    ps["routing_regs"].add("write")
  else:
    for pe, info in pass_rec["exports_alloc"].items():
      ps["routing"]["write"][pe] = pe
      ps["routing_bound"]["write"].add(pe)
      ps["bank_halves"][("write", pe)] = (0, 1) if pass_rec.get("full", False) else (info["half"],)
  resolve_idle_routing(ps)
  for slot, nibbles in ps["routing"].items():
    ps["lines"].append(f"vme_icn({ROUTING_NAMES[slot]}, 0x{sum(nibble << 4 * i for i, nibble in enumerate(nibbles)):08x});")
  ps["lines"].append(f"vme_icn(SWEN, fu_on(0b{swen_mask(ps['secondary']):04b}));")
  emit_pipeline_modifier(pass_rec, ps)
  return ps


def emit_pipeline_sequence(passes):
  lines, prev = [], None
  for i in range(0, len(passes), 2):
    pair = passes[i:i + 2]
    lines.append("vmeLibStart();")
    lines.extend(pair[0]["lines"] if prev is None else register_delta(prev, pair[0]))
    lines.append("vmeLibProcessAsync();")
    if len(pair) == 2:
      lines.append("_vmeLibStart();")
      lines.extend(register_delta(pair[0], pair[1]))
      lines.append("vmeLibProcessAsync();")
    lines.append("vmeLibFinishAsync();")
    prev = pair[-1]
  return lines


def warn_wide_shifts(flat, state):
  for op in flat["operations"]:
    if op["kind"] in ("mul", "mul_cst", "mul_vec", "mac"):
      continue
    amt = op.get("shift") if op.get("shift") is not None else op["numbers"].get("n", op["numbers"].get("c") if op["kind"] in ("shl_cst", "shl_cst_u", "shr_cst_u", "shr_cst") else None)
    if isinstance(amt, int) and amt >= 24:
      warn(state, op["line"], f"shift by {amt} on 24-bit VME value (bits above 23 are sign-extended or lost)")


def compile_pipeline(state, env):
  flow = expand_flow(state, env)
  flat = flatten_flow(flow, state.get("compat"))
  warn_wide_shifts(flat, state)
  sched = schedule_flow(flat)
  alloc = assign_flow_buffers(sched, state["loads"], state.get("owner") or "")
  built = [build_pipeline_pass(p, alloc["alloc"], alloc["load_offsets"], alloc["count"], state, state["flow"][-1]) for p in alloc["passes"]]
  state["passes"] = built
  state["stage_lines"] = [built[0]["lines"]] + [register_delta(built[i - 1], built[i]) for i in range(1, len(built))]
  state["output_buffers"] = alloc["output_buffers"]
  return emit_pipeline_sequence(built), alloc["output_buffer"]
