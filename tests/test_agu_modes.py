import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmeg.blocks import find_blocks
from vmeg.kernel import generate


def compile_kernel(body, mode="direct"):
  src = f".kernel k {mode} {{\n{body}\n}}\n"
  block = find_blocks(src)[0]
  return generate(src, block)


class AguModesCompilerTest(unittest.TestCase):
  def test_all_modes_0_to_15_emit_mode_macro(self):
    for m in range(16):
      out = compile_kernel(f"  Agu({m}) t = {{ count: 7 }};\n  .pe0 {{ .top = t; .spad = top0 + top0; }}")
      expected = "VME_DEF_MODE" if m == 4 else f"agu_mode({m})"
      self.assertIn(f"vme_pe0(agu_top(MODE), {expected});", out)

  def test_inner1_reverse_inner_bitrev_modulo_decim_last_only(self):
    out = compile_kernel(
      "  Agu(7) r = { count: 31, inner0: { count: 7, step: 1 }, inner1: { count: 3, step: 1 } };\n"
      "  Agu(6) w = { count: 31, inner0: { count: 3, step: 1 }, reverse: true, reverseInner: true, decim: true, cyc: 6 };\n"
      "  .pe0 { .top = r; .write = w; .spad = top0 + top0; }"
    )
    self.assertIn("vme_pe0(agu_top(INNER_1), 3 << 16, 1);", out)
    self.assertIn("vme_pe0(agu_write(FORMAT_0), 0x10000000, 0x20000000);", out)
    self.assertIn("vme_pe0(agu_write(FORMAT_1), 0x04030000);", out)

    out = compile_kernel(
      "  Agu(12) r = { count: 31, step: 5, modulo: 32 };\n"
      "  Agu(4) w = { count: 31, bitrev: 5, lastOnly: true, cyc: 6 };\n"
      "  .pe0 { .top = r; .write = w; .spad = top0 + top0; }"
    )
    self.assertIn("vme_pe0(agu_top(FORMAT_1), 0x20);", out)
    self.assertIn("vme_pe0(agu_write(FORMAT_1), 0x20000005 | 0x08030000);", out)

  def test_stall_rejections(self):
    with self.assertRaisesRegex(ValueError, "step 0 in Agu\\(4\\) stalls"):
      compile_kernel("  Agu(4) t = { count: 15, step: 0 };\n  .pe0 { .top = t; .spad = top0 + top0; }")
    with self.assertRaisesRegex(ValueError, "even step 2 with odd count 15 in Agu\\(4\\) stalls"):
      compile_kernel("  Agu(4) t = { count: 15, step: 2 };\n  .pe0 { .top = t; .spad = top0 + top0; }")
    with self.assertRaisesRegex(ValueError, "step 0 in Agu\\(2\\) stalls"):
      compile_kernel("  Agu(2) t = { count: 15, step: 0 };\n  .pe0 { .top = t; .spad = top0 + top0; }")
    with self.assertRaisesRegex(ValueError, "Agu\\(12\\) with count 1023 and modulo 32 stalls"):
      compile_kernel("  Agu(12) t = { count: 1023, modulo: 32 };\n  .pe0 { .top = t; .spad = top0 + top0; }")
    with self.assertRaisesRegex(ValueError, "modulo is only supported in Agu\\(12\\)"):
      compile_kernel("  Agu(4) t = { count: 15, modulo: 8 };\n  .pe0 { .top = t; .spad = top0 + top0; }")

  def test_agu_8c_slow_warnings(self):
    for extra, expected in (("", "modulo 0"), (", modulo: 1", "modulo 1"), (", modulo: 3", "modulo 3"), (", modulo: 5", "modulo 5")):
      with self.subTest(extra=extra):
        warnings = []
        src = f".kernel k direct {{\n  Agu(12) t = {{ count: 59, step: 5{extra} }};\n  .pe0 {{ .top = t; .spad = top0 + top0; }}\n}}\n"
        generate(src, find_blocks(src)[0], warnings)
        self.assertTrue(any("AGU-8C-SLOW" in msg and expected in msg for _, msg in warnings), warnings)
    warnings_ok = []
    src_ok = ".kernel k direct {\n  Agu(12) t = { count: 59, step: 5, modulo: 4 };\n  .pe0 { .top = t; .spad = top0 + top0; }\n}\n"
    generate(src_ok, find_blocks(src_ok)[0], warnings_ok)
    self.assertFalse(any("AGU-8C-SLOW" in msg for _, msg in warnings_ok), warnings_ok)


if __name__ == "__main__":
  unittest.main()
