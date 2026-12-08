import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmee.listing import emulations
from vmeg.blocks import find_blocks
from vmegc import render


def translated(text):
  return render(text, find_blocks(text), "t.vmeg.cpp")


def code(text):
  return "\n".join(line for line in translated(text).split("\n") if not line.startswith("#line") and line.strip())


KERNEL = ".kernel k direct {\n  Agu t = { count: 3 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n"
CALL = "@kernel k config | exec {\n%s}\n"


class DeclareTest(unittest.TestCase):
  def test_a_declare_block_gives_its_variables_to_the_kernels_and_the_calls_of_its_level_and_below(self):
    places = (
      "@declare { Int a = 1; }\n"
      "void f(void) {\n  @declare { Int b = 2; }\n  @emulate \"e\" {\n    @declare { Int c = 3; }\n    @kernel k config | exec { }\n  }\n}\n"
    )
    self.assertEqual([kind for kind, _, _, _ in find_blocks(KERNEL + places)], ["kernel", "declare", "declare", "emulate-block", "declare", "kernel-block", "kernel-block-end", "emulate-block-end"])
    self.assertNotIn("declare", translated(KERNEL + places))
    errors = {
      "@declare\nvoid f(void) {}\n": "line 1: @declare is followed by a block { ... }",
      "@declare {\n  Int x = 1;\n": "line 1: unterminated @declare block",
      "@declare {\n  Int x = 1;\n  .load { .transfer = t; }\n}\n": "line 3: only Agu, Staging, Transfer and Int variables are accepted in @declare",
      "@declare {\n  Int x = 1;\n  Int x = 2;\n}\n": "line 3: 'x' is already declared in a @declare, at line 2",
    }
    for text, message in errors.items():
      with self.subTest(text=text):
        with self.assertRaises(ValueError) as ctx:
          translated(text)
        self.assertEqual(str(ctx.exception), message)
    shared = "@declare { Int stride = 8; Agu top = { count: 3, step: stride }; }\n.kernel a direct {\n  .pe0 { .top = top; .spad = top0 + top0; }\n}\n.kernel b direct {\n  .pe2 { .top = top; .spad = top2 + top2; }\n}\n@kernel a config | exec\nvoid fa(void) {}\n@kernel b config | exec\nvoid fb(void) {}\n"
    out = code(shared)
    self.assertIn("vme_pe0(agu_top(COUNT), agu_step(8), 3);", out)
    self.assertIn("vme_pe2(agu_top(COUNT), agu_step(8), 3);", out)
    staging = "@declare { Staging x; Agu top = { count: 3 }, write = { count: 3, cyc: auto }; }\n.kernel a direct {\n  .pe0 { .top = top; .write = write; x = top0 + top0; .spad = x + top0; }\n}\n.kernel b direct {\n  .pe2 { .top = top; .write = write; x = top2 + top2; .spad = x + top2; }\n}\n@kernel a config | exec\nvoid fa(void) {}\n@kernel b config | exec\nvoid fb(void) {}\n"
    out = code(staging)
    self.assertIn("vme_mux(STAGING_0, TOP_0)", out)
    self.assertIn("vme_mux(STAGING_2, TOP_2)", out)
    scoped = KERNEL + "void f(void) {\n  @declare { Int local = 2; }\n  @kernel k config | exec {\n    Int local = 5;\n  }\n}\n"
    with self.assertRaisesRegex(ValueError, "line 8: 'local' is defined twice"):
      translated(scoped)
    other = KERNEL + "void f(void) {\n  @declare { Int local = 2; }\n  @kernel k config | exec { }\n}\nvoid g(void) {\n  @kernel k config | exec {\n    Int local = 5;\n  }\n}\n"
    translated(other)
    with self.assertRaisesRegex(ValueError, "line 3: 'stride' is defined twice"):
      translated("@declare { Int stride = 8; }\n.kernel k direct {\n  Int stride = 4;\n  Agu t = { count: 3 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\n")
    local_transfer = "volatile Buffer a[4];\n.kernel k direct {\n  Transfer in = { memory: a, count: 3 };\n  .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n  Agu t = { count: 3 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\n"
    declared_transfer = "volatile Buffer a[4];\n@declare { Transfer in = { memory: a, count: 3 }; }\n.kernel k direct {\n  .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n  Agu t = { count: 3 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\n"
    declared = code(declared_transfer)
    self.assertIn("typedef struct { const volatile void* memory; u32 count; } VmegTransfer;", declared)
    self.assertIn("VmegTransfer vmeVarIn = { a, 3 };", declared)
    self.assertIn("vmeTransferLoad(&vmeVarIn, VME_TOP_BUFF0_WOFF);", declared)
    self.assertIn("static inline void vmeTransferLoad(const VmegTransfer* transfer, u32 spadOffset) {", declared)
    self.assertIn("vme_dma(ITERATION, DIMS, transfer->count);", declared)
    self.assertNotIn("kInLoad", declared)
    self.assertIn("kInLoad(a, VME_TOP_BUFF0_WOFF);", code(local_transfer))
    words = "volatile Buffer a[4];\n@declare {\n  Int last = 3;\n  Transfer(Words) w = { memory: a, count: last, gap: 1, step: 4, group: { size: 3, outer: 16, inner: 1 } };\n  Transfer(Words) z = { memory: a, count: 3 };\n}\n"
    out = code(words)
    self.assertIn("typedef struct { const volatile void* memory; u32 count; u32 gap; u32 step; u32 groupSize; u32 groupOuter; u32 groupInner; } VmegTransferWords;", out)
    self.assertIn("VmegTransferWords vmeVarW = { a, 3, 1, 4, 3, 16, 1 };", out)
    self.assertIn("VmegTransferWords vmeVarZ = { a, 3, 0, 0, 0, 0, 0 };", out)
    self.assertNotIn("VmegTransfer;", out)
    used = "volatile Buffer a[16], b[16];\n@declare {\n  Transfer in = { memory: a, count: 15 };\n  Transfer(Words) w = { memory: b, count: 15, step: 4 };\n}\n.kernel k direct {\n  .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n  .load { .transfer = w; .scope = global; .offsets { .top1 = 0; } }\n  .store { .transfer = in; .scope = global; .offsets { .base0 = 0; } }\n  Agu t = { count: 15 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\nvoid g(void) {\n  @kernel k config | exec {\n    .load { .transfer = in; .scope = global; .offsets { .top2 = 4; } }\n  }\n}\n"
    out = code(used)
    for name in ("vmeTransferLoad", "vmeTransferLoadWords", "vmeTransferStore"):
      self.assertEqual(out.count(f"static inline void {name}("), 1)
    self.assertIn("vme_dma(ITERATION, DIMS, transfer->count, transfer->gap);", out)
    self.assertIn("vme_dma(CTRL, VALUE, 0x58);", code(used.replace(".load { .transfer = w;", ".store { .transfer = w;")))
    self.assertEqual(out.count("vmeTransferLoad(&vmeVarIn, VME_TOP_BUFF0_WOFF);"), 2)
    self.assertIn("vmeTransferLoad(&vmeVarIn, VME_TOP_BUFF2_WOFF + 4);", out)
    self.assertIn("vmeTransferLoadWords(&vmeVarW, VME_TOP_BUFF1_WOFF);", out)
    self.assertIn("vmeTransferStore(&vmeVarIn, VME_BASE_BUFF0_WOFF);", out)
    waits = "volatile Buffer a[16], b[16];\n@declare {\n  Transfer in = { memory: a, count: 15 };\n  Transfer other = { memory: b, count: 7 };\n}\n.kernel k direct {\n  .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n  .load { .transfer = %s; .scope = global; .offsets { .top1 = 0; } }\n  Agu t = { count: 15 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\n"
    self.assertEqual(code(waits % "in").count("meCoreDMACPrimWaitTransferFinish();"), 1)
    spread = "volatile Buffer a[16], b[16];\n@declare {\n  Int last = 7;\n  Transfer(Words) w = { memory: a, count: 15, step: 4, group: { size: 3, outer: 16, inner: 1 } };\n}\n.kernel k direct {\n  .load { .transfer = { ...w, memory: b, count: last, group: { ..., outer: 8 } }; .scope = global; .offsets { .top0 = 0; .top1 = 4; } }\n  .store { .transfer = { ...w, group: { size: 1, outer: 2, inner: 3 } }; .scope = global; .offsets { .base0 = 0; } }\n  Agu t = { count: 15 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\n"
    out = code(spread)
    for line in ("VmegTransferWords vmeCopyVar = vmeVarW;", "vmeCopyVar.memory = b;", "vmeCopyVar.count = 7;", "vmeCopyVar.groupOuter = 8;", "vmeTransferLoadWords(&vmeCopyVar, VME_TOP_BUFF0_WOFF);", "vmeTransferLoadWords(&vmeCopyVar, VME_TOP_BUFF1_WOFF + 4);", "vmeCopyVar.groupSize = 1;", "vmeCopyVar.groupInner = 3;", "vmeTransferStoreWords(&vmeCopyVar, VME_BASE_BUFF0_WOFF);"):
      self.assertIn(line, out)
    self.assertNotIn("vmeCopyVar.groupSize = 3", out)
    listed = "volatile Buffer one[16], two[16];\n@declare {\n  Int last = 7;\n  Transfer in = { memory: one, count: 15 };\n  Transfer(Words) w = { memory: one, count: 15, step: 4, group: { size: 3, outer: 16, inner: 1 } };\n}\n.kernel d direct {\n  Agu t = { count: 3 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\nvoid meLibOnProcess(void) {\n  @emulate \"e\" {\n    @kernel d config {\n      .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n      .load { .transfer = { ...in, memory: two, count: last }; .scope = global; .offsets { .top1 = 0; } }\n      .load { .transfer = { ...w, count: last, group: { ..., outer: 8 } }; .scope = global; .offsets { .top2 = 0; } }\n    }\n    @kernel d exec {\n      .store { .transfer = { ...in, memory: two, count: 3 }; .scope = global; .offsets { .base0 = 0; } }\n    }\n  }\n}\n"
    entry = emulations(listed)[0]
    self.assertEqual([(link[0], link[1], link[3], link[5]) for link in entry["global"]], [("TOP_0", 16, "one", False), ("TOP_1", 8, "two", False), ("TOP_2", 8, "one", True)])
    self.assertEqual([(link[0], link[1], link[3]) for link in entry["stores"]["global"]], [("BASE_0", 4, "two")])
    named = "volatile Buffer a[16], b[16];\n@declare {\n  Transfer in = { memory: a, count: 15 };\n  Transfer(Words) w = { memory: a, count: 15, step: 4, group: { size: 3, outer: 16, inner: 1 } };\n  Transfer second = { ...in, memory: b };\n  Transfer(Words) w2 = { ...w, count: 7, group: { ..., outer: 8 } };\n}\n.kernel k direct {\n  Transfer(Words) local = { ...w, count: 3 };\n  .load { .transfer = second; .scope = global; .offsets { .top0 = 0; } }\n  .load { .transfer = w2; .scope = global; .offsets { .top1 = 0; } }\n  .load { .transfer = local; .scope = global; .offsets { .top2 = 0; } }\n  Agu t = { count: 15 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\n"
    out = code(named)
    self.assertIn("VmegTransfer vmeVarSecond = { b, 15 };", out)
    self.assertIn("VmegTransferWords vmeVarW2 = { a, 7, 0, 4, 3, 8, 1 };", out)
    self.assertIn("vmeTransferLoad(&vmeVarSecond, VME_TOP_BUFF0_WOFF);", out)
    self.assertIn("vmeTransferLoadWords(&vmeVarW2, VME_TOP_BUFF1_WOFF);", out)
    self.assertIn("static inline void kLocalLoad(const volatile void* memory, u32 spadOffset) {", out)
    self.assertIn("vme_dma(ITERATION, DIMS, 3, 0);", out)
    for declaration, message in (("Transfer x = { ...nope, memory: b };", "line 5: unknown Transfer variable 'nope'"), ("Transfer(Words) x = { ...in, memory: b };", "line 5: Transfer x is a Transfer(Words), its base 'in' is a Transfer")):
      with self.assertRaises(ValueError) as ctx:
        translated("volatile Buffer a[16], b[16];\n@declare {\n  Transfer in = { memory: a, count: 15 };\n  Transfer(Words) w = { memory: a, count: 15 };\n  " + declaration + "\n}\n")
      self.assertEqual(str(ctx.exception), message)
    halves = "volatile Buffer a[16], b[16];\n@declare {\n  Transfer(Halves) h = { memory: a, count: 3, gap: 1, step: 4, group: { size: 1, outer: 4, inner: 1 } };\n}\n.kernel k direct {\n  .load { .transfer = h; .scope = global; .offsets { .top0 = 0; } }\n  .store { .transfer = { ...h, memory: b, count: 1 }; .scope = global; .offsets { .base0 = 0; } }\n  Agu t = { count: 7 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n@kernel k config | exec\nvoid f(void) {}\n"
    out = code(halves)
    for line in (
      "typedef struct { const volatile void* memory; u32 count; u32 gap; u32 step; u32 groupSize; u32 groupOuter; u32 groupInner; } VmegTransferHalves;",
      "VmegTransferHalves vmeVarH = { a, 3, 1, 4, 1, 4, 1 };",
      "vme_dma(CTRL, VALUE, 0x52);",
      "vme_dma(CTRL, VALUE, 0x5a);",
      "vmeTransferLoadHalves(&vmeVarH, VME_TOP_BUFF0_WOFF);",
      "VmegTransferHalves vmeCopyVar = vmeVarH;",
      "vmeTransferStoreHalves(&vmeCopyVar, VME_BASE_BUFF0_WOFF);",
    ):
      self.assertIn(line, out)
    out = code(halves.replace("Halves", "Bytes"))
    for line in (
      "typedef struct { const volatile void* memory; u32 count; u32 gap; u32 step; u32 groupSize; u32 groupOuter; u32 groupInner; } VmegTransferBytes;",
      "VmegTransferBytes vmeVarH = { a, 3, 1, 4, 1, 4, 1 };",
      "vme_dma(CTRL, VALUE, 0x53);",
      "vme_dma(CTRL, VALUE, 0x5b);",
      "vmeTransferLoadBytes(&vmeVarH, VME_TOP_BUFF0_WOFF);",
      "vmeTransferStoreBytes(&vmeCopyVar, VME_BASE_BUFF0_WOFF);",
    ):
      self.assertIn(line, out)


TRANSFER_ARRAY_LOOP = """
volatile Buffer a[16], b[16];
.kernel k direct {
  Transfer in[2] = { { memory: a, count: 7 }, { memory: b, count: 15 } };
  for i in 0..1 {
    .load { .transfer = in[i]; .scope = global; .offsets { top[i] = 0; } }
  }
  Agu t = { count: 3 };
  .pe0 { .top = t; .spad = top0 + top0; }
}
@kernel k config | exec
void f(void) {}
"""

TRANSFER_ARRAY_MANUAL = """
volatile Buffer a[16], b[16];
.kernel k direct {
  Transfer in[2] = { { memory: a, count: 7 }, { memory: b, count: 15 } };
  .load { .transfer = in[0]; .scope = global; .offsets { .top0 = 0; } }
  .load { .transfer = in[1]; .scope = global; .offsets { .top1 = 0; } }
  Agu t = { count: 3 };
  .pe0 { .top = t; .spad = top0 + top0; }
}
@kernel k config | exec
void f(void) {}
"""


class TransferArrayTest(unittest.TestCase):
  def test_an_array_in_a_loop_gives_the_code_of_the_scalars_written_one_by_one(self):
    self.assertEqual(code(TRANSFER_ARRAY_LOOP), code(TRANSFER_ARRAY_MANUAL))

  def test_elements_can_be_assigned_and_used_in_load_and_store(self):
    source = """volatile Buffer a[16], b[16];
.kernel k direct {
  Transfer in[2];
  in[0] = { memory: a, count: 7 };
  in[1] = { memory: b, count: 15 };
  .load { .transfer = in[0]; .scope = global; .offsets { .top0 = 0; } }
  .store { .transfer = in[1]; .scope = global; .offsets { .base0 = 0; } }
  Agu t = { count: 3 };
  .pe0 { .top = t; .spad = top0 + top0; }
}
@kernel k config | exec
void f(void) {}
"""
    out = code(source)
    self.assertIn("kIn0Load(a, VME_TOP_BUFF0_WOFF);", out)
    self.assertIn("kIn1Store(b, VME_BASE_BUFF0_WOFF);", out)

  def test_an_array_can_be_declared_in_declare_block(self):
    source = """volatile Buffer a[16], b[16];
@declare {
  Transfer in[2] = { { memory: a, count: 7 }, { memory: b, count: 15 } };
  Transfer(Words) w[2] = { { memory: a, count: 3, step: 2 }, { memory: b, count: 7, step: 4 } };
}
.kernel k direct {
  .load { .transfer = in[0]; .scope = global; .offsets { .top0 = 0; } }
  .load { .transfer = w[1]; .scope = global; .offsets { .top1 = 0; } }
  .store { .transfer = in[1]; .scope = global; .offsets { .base0 = 0; } }
  Agu t = { count: 3 };
  .pe0 { .top = t; .spad = top0 + top0; }
}
@kernel k config | exec
void f(void) {}
"""
    out = code(source)
    self.assertIn("VmegTransfer vmeVarIn0 = { a, 7 };", out)
    self.assertIn("VmegTransfer vmeVarIn1 = { b, 15 };", out)
    self.assertIn("VmegTransferWords vmeVarW0 = { a, 3, 0, 2, 0, 0, 0 };", out)
    self.assertIn("VmegTransferWords vmeVarW1 = { b, 7, 0, 4, 0, 0, 0 };", out)
    self.assertIn("vmeTransferLoad(&vmeVarIn0, VME_TOP_BUFF0_WOFF);", out)
    self.assertIn("vmeTransferLoadWords(&vmeVarW1, VME_TOP_BUFF1_WOFF);", out)
    self.assertIn("vmeTransferStore(&vmeVarIn1, VME_BASE_BUFF0_WOFF);", out)

  def test_spread_of_array_elements_in_declarations_and_load(self):
    source = """volatile Buffer a[16], b[16], c[16];
@declare {
  Transfer in[2] = { { memory: a, count: 7 }, { memory: b, count: 15 } };
  Transfer copy[2] = { { ...in[0], memory: c }, { ...in[1], count: 3 } };
}
.kernel k direct {
  .load { .transfer = copy[0]; .scope = global; .offsets { .top0 = 0; } }
  .load { .transfer = { ...in[1], memory: c, count: 5 }; .scope = global; .offsets { .top1 = 0; } }
  Agu t = { count: 3 };
  .pe0 { .top = t; .spad = top0 + top0; }
}
@kernel k config | exec
void f(void) {}
"""
    out = code(source)
    self.assertIn("VmegTransfer vmeVarCopy0 = { c, 7 };", out)
    self.assertIn("VmegTransfer vmeVarCopy1 = { b, 3 };", out)
    self.assertIn("vmeTransferLoad(&vmeVarCopy0, VME_TOP_BUFF0_WOFF);", out)
    self.assertIn("VmegTransfer vmeCopyVar = vmeVarIn1;", out)
    self.assertIn("vmeCopyVar.memory = c;", out)
    self.assertIn("vmeCopyVar.count = 5;", out)
    self.assertIn("vmeTransferLoad(&vmeCopyVar, VME_TOP_BUFF1_WOFF);", out)

  def test_emulations_finds_declare_blocks_with_transfer_arrays(self):
    source = """volatile Buffer a[16], b[16];
@declare {
  Transfer in[2] = { { memory: a, count: 7 }, { memory: b, count: 15 } };
}
.kernel k direct {
  Agu t = { count: 3 };
  .pe0 { .top = t; .spad = top0 + top0; }
}
void meLibOnProcess(void) {
  @emulate "e" {
    @kernel k config {
      .load { .transfer = in[0]; .scope = global; .offsets { .top0 = 0; } }
      .load { .transfer = in[1]; .scope = global; .offsets { .top1 = 0; } }
    }
  }
}
"""
    entry = emulations(source)[0]
    self.assertEqual([(link[0], link[1], link[3]) for link in entry["global"]], [("TOP_0", 8, "a"), ("TOP_1", 16, "b")])

  def test_the_misuse_of_an_array_is_refused_with_the_line(self):
    cases = [
      ("Transfer in[0];", "line 3: in[...]: array size must be a number of 1 or more"),
      ("Transfer in[2] = { { memory: a, count: 1 }, { memory: a, count: 2 }, { memory: a, count: 3 } };", "line 3: in[...]: too many initializers (3 for size 2)"),
      ("Transfer in[2];\n  .load { .transfer = in[0]; }", "line 4: the Transfer variable 'in[0]' is read before it is set"),
      ("Transfer in[2] = { { memory: a, count: 1 } };\n  .load { .transfer = in; }", "line 4: 'in' is an array, write in[...]"),
      ("Transfer in = { memory: a, count: 1 };\n  .load { .transfer = in[0]; }", "line 4: 'in' is not an array"),
      ("Transfer in[2] = { { memory: a, count: 1 } };\n  .load { .transfer = in[2]; }", "line 4: in[2]: index out of range (0 to 1)"),
      ("Transfer in[2] = { { memory: a, count: 1 } };\n  .load { .transfer = in[-1]; }", "line 4: in[-1]: index out of range (0 to 1)"),
      ("Transfer in[2];\n  in[0] = 5;", "line 4: 'in' is a Transfer variable, it takes parameters between braces"),
      ("Staging s[2];\n  Transfer s = { memory: a, count: 1 };", "line 4: 's' is already declared as a Staging variable"),
      ("Int a[2];\n  Transfer a = { memory: a, count: 1 };", "line 4: 'a' is already declared as an Int variable"),
      ("Agu t[2];\n  Transfer t = { memory: a, count: 1 };", "line 4: 't' is already declared as an Agu variable"),
      ("Transfer in[2];\n  Transfer in = { memory: a, count: 1 };", "line 4: the Transfer variable 'in' is declared twice"),
      ("Transfer in[2];\n  Transfer in[2];", "line 4: the Transfer variable 'in' is declared twice"),
      ("Agu t[2] = { { count: 3 } };\n  .load { .transfer = t[0]; }", "line 4: 't' is an Agu variable, only a Transfer variable can be used in .load"),
      ("Staging s[2];\n  .load { .transfer = s[0]; }", "line 4: 's' is a Staging variable, only a Transfer variable can be used in .load"),
      ("Transfer in[2] = { { memory: a, count: 1 } };\n  .pe0 { in[0] = 5; }", "line 4: 'in' is a Transfer variable, only a Staging variable can receive an operation"),
    ]
    for body, message in cases:
      text = f"volatile Buffer a[16];\n.kernel k direct {{\n  {body}\n}}\n@kernel k config | exec\nvoid f(void) {{}}\n"
      with self.subTest(body=body):
        with self.assertRaises(ValueError) as ctx:
          translated(text)
        self.assertTrue(str(ctx.exception).endswith(message), str(ctx.exception))
    with self.assertRaises(ValueError) as ctx:
      translated("volatile Buffer a[16];\n@declare { Transfer in[2]; }\n")
    self.assertIn("the Transfer variable 'in[0]' is read before it is set", str(ctx.exception))
    with self.assertRaises(ValueError) as ctx:
      translated("volatile Buffer a[16], b[16];\n@declare {\n  Transfer in[2] = { { memory: a, count: 15 }, { memory: b, count: 15 } };\n  Transfer(Words) w = { ...in[0], memory: b };\n}\n")
    self.assertIn("Transfer w is a Transfer(Words), its base 'in[0]' is a Transfer", str(ctx.exception))


if __name__ == "__main__":
  unittest.main()
