import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import vmegc
from vmeg.blocks import find_blocks
from vmeg.cache import cache_path, kernel_hash, load_cache
from vmegc import main as vmegc_main

SAMPLE = (
  "volatile Buffer src[8];\n"
  ".kernel k1 direct {\n"
  "  Agu t = { count: 7 };\n"
  "  .pe0 { .top = t; .spad = top0 + top0; }\n"
  "}\n"
  ".kernel k2 direct {\n"
  "  Agu t = { count: 7 };\n"
  "  .pe0 { .top = t; .spad = top0; }\n"
  "}\n"
  "void f(void) {\n"
  "  @kernel k1 config | exec {}\n"
  "  @kernel k2 config | exec {}\n"
  "}\n"
)


def run_cli(args):
  err = io.StringIO()
  with contextlib.redirect_stderr(err):
    code = vmegc_main(args)
  return code, err.getvalue()


class CacheTest(unittest.TestCase):
  def test_kernel_hash_invalidation(self):
    base = kernel_hash("k", "body1", None, False, "t1")
    self.assertNotEqual(base, kernel_hash("k", "body2", None, False, "t1"))
    self.assertNotEqual(base, kernel_hash("k", "body1", "fat", False, "t1"))
    self.assertNotEqual(base, kernel_hash("k", "body1", None, True, "t1"))
    self.assertNotEqual(base, kernel_hash("k", "body1", None, False, "t2"))

  def test_cache_hit_and_no_cache(self):
    with tempfile.TemporaryDirectory() as tmp:
      src = os.path.join(tmp, "a.vmeg.c")
      out = os.path.join(tmp, "a.c")
      with open(src, "w", encoding="utf-8") as f:
        f.write(SAMPLE)
      code, err = run_cli([src, "-o", out])
      self.assertEqual(code, 0)
      self.assertIn("kernel k1 compiling...", err)
      self.assertIn("kernel k1 transpiled", err)
      self.assertTrue(os.path.exists(cache_path(out)))

      code, err = run_cli([src, "-o", out])
      self.assertEqual(code, 0)
      self.assertIn("kernel k1 cached", err)
      self.assertIn("kernel k2 cached", err)

      code, err = run_cli([src, "-o", out, "--no-cache"])
      self.assertEqual(code, 0)
      self.assertIn("kernel k1 compiling...", err)
      self.assertNotIn("cached", err)

  def test_partial_save_on_error(self):
    orig_generate = vmegc.generate

    def fail_on_k2(text, block, found=None, compat=None, staged=False):
      if block[0] == "kernel" and vmegc.kernel_name(text, block) == "k2":
        raise ValueError("boom")
      return orig_generate(text, block, found, compat, staged)

    with tempfile.TemporaryDirectory() as tmp:
      src = os.path.join(tmp, "b.vmeg.c")
      out = os.path.join(tmp, "b.c")
      with open(src, "w", encoding="utf-8") as f:
        f.write(SAMPLE)
      blocks = find_blocks(SAMPLE)
      err = io.StringIO()
      with mock.patch.object(vmegc, "generate", side_effect=fail_on_k2):
        with contextlib.redirect_stderr(err):
          with self.assertRaisesRegex(ValueError, "boom"):
            vmegc.translate(SAMPLE, blocks, src, cache_file=cache_path(out))
      output = err.getvalue()
      self.assertIn("kernel k1 transpiled", output)
      self.assertIn("kernel k2 compiling...", output)
      saved = load_cache(cache_path(out))
      self.assertIn("k1", saved)
      self.assertNotIn("k2", saved)


if __name__ == "__main__":
  unittest.main()
