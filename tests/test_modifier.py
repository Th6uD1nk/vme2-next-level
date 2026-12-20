import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmeg.blocks import find_blocks
from vmeg.kernel import generate, register_delta


def compile_kernel(body, mode="direct"):
  src = f".kernel k {mode} {{\n{body}\n}}\n"
  block = find_blocks(src)[0]
  return generate(src, block)


class ModifierCompilerTest(unittest.TestCase):
  def test_post_butterfly_shift_clamp_and_c_fields(self):
    out = compile_kernel(
      "  Agu t = { count: 7 };\n"
      "  .pe0 { .top = t; .spad = top0; }\n"
      "  .post {\n"
      "    .pe0 = (pe0 + pe1 + 1) >> 1;\n"
      "    .pe1 = pe0 - pe1;\n"
      "    .pe2 = pe0 + pe1 + pe2 + pe3;\n"
      "    .pe3 = pe3;\n"
      "    .clamp = 16;\n"
      "    .delay0 = true;\n"
      "    .delay2 = true;\n"
      "    .bias = 2;\n"
      "  }"
    )
    expected_a = (1 << 8) | (1 << 16) | (1 << 17) | (16 << 18) | 0x58
    expected_b = 16 << 18
    expected_c = (1 << 2) | (1 << 0) | (2 << 14) | (16 << 18)
    self.assertIn(f"vme_mod(A, 0x{expected_a:08x});", out)
    self.assertIn(f"vme_mod(B, 0x{expected_b:08x});", out)
    self.assertIn(f"vme_mod(C, 0x{expected_c:08x});", out)

  def test_post_uclamp_hold_and_raw(self):
    out = compile_kernel(
      "  Agu t = { count: 7 };\n"
      "  .pe0 { .top = t; .spad = top0; }\n"
      "  .post {\n"
      "    .pe0 = pe0 + pe1;\n"
      "    .hold0 = true;\n"
      "    .uclamp = 12;\n"
      "    .rawC = 0x20000400;\n"
      "  }"
    )
    expected_a = (1 << 29) | (1 << 24) | (12 << 18) | 0x40
    expected_b = (1 << 24) | (12 << 18)
    self.assertIn(f"vme_mod(A, 0x{expected_a:08x});", out)
    self.assertIn(f"vme_mod(B, 0x{expected_b:08x});", out)
    self.assertIn("vme_mod(C, 0x20000400);", out)

  def test_register_delta_resets_vme_mod(self):
    pass1 = {"lines": ["vme_mod(A, 0x00000055);", "vme_mod(C, 0x00000005);"], "secondary": set()}
    pass2 = {"lines": ["vme_mod(A, 0x000000aa);"], "secondary": set()}
    delta = register_delta(pass1, pass2)
    self.assertIn("vme_mod(C, 0);", delta)
    self.assertIn("vme_mod(A, 0x000000aa);", delta)

  def test_post_rejections(self):
    with self.assertRaisesRegex(ValueError, "duplicate .post block"):
      compile_kernel("  .post { .pe0 = pe0; }\n  .post { .pe1 = pe1; }")
    with self.assertRaisesRegex(ValueError, "not allowed in a pipeline kernel"):
      compile_kernel("  .post { .pe0 = pe0; }", mode="pipeline")
    with self.assertRaisesRegex(ValueError, "only supports '>> 1'"):
      compile_kernel("  .post { .pe0 = (pe0 + pe1) >> 2; }")
    with self.assertRaisesRegex(ValueError, "subtraction must be pe0 - pe1"):
      compile_kernel("  .post { .pe0 = pe1 - pe0; }")
    with self.assertRaisesRegex(ValueError, "width must be a number from 1 to 24"):
      compile_kernel("  .post { .clamp = 25; }")

  def test_regs_raw_modifiers(self):
    out = compile_kernel(
      "  Agu t = { count: 7 };\n"
      "  .pe0 { .top = t; .spad = top0; }\n"
      "  .regs { .icn { .modA = 0x00000055; .modB = 0x00000800; .modC = 0x20000400; } }"
    )
    self.assertIn("vme_mod(A, 0x00000055);", out)
    self.assertIn("vme_mod(B, 0x00000800);", out)
    self.assertIn("vme_mod(C, 0x20000400);", out)


if __name__ == "__main__":
  unittest.main()
