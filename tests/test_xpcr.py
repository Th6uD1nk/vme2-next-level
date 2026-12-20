import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmeg.blocks import find_blocks
from vmeg.kernel import generate, register_delta
from vmee.agu import xpcr_unpack_stream
from vmee.machine import Emulator
from vmee.memory import BASE_OFFSET, BUFFER_WORDS, TOP_OFFSET
from vmee.registers import ROUTING_REGISTERS, XPCR_REGISTER, agu_register, decode_xpcr, fu_register


def make_xpcr_emu(values, xpcr, count=8):
  emu = Emulator()
  emu.registers[ROUTING_REGISTERS["top"]] = 0x3210
  emu.registers[ROUTING_REGISTERS["base"]] = 0x4444
  emu.registers[ROUTING_REGISTERS["write"]] = 0x3210
  emu.registers[XPCR_REGISTER] = xpcr
  for i, val in enumerate(values):
    emu.scratchpad.write(TOP_OFFSET + i, val)
  emu.registers[agu_register(0, "top", "mode")] = 0x84000000
  emu.registers[agu_register(0, "top", "count")] = 0x00010000 | (count - 1)
  emu.registers[agu_register(0, "write", "mode")] = 0x84060000
  emu.registers[agu_register(0, "write", "count")] = 0x00010000 | (count - 1)
  emu.registers[fu_register(0, "primary")] = 0x004 << 12
  return emu


class XpcrTest(unittest.TestCase):
  def test_decode_xpcr(self):
    d = decode_xpcr(0x8008000c)
    self.assertTrue(d["active"])
    self.assertEqual(d["top"], [4, 0, 0, 0])
    self.assertEqual(d["base"], [4, 0, 0, 0])
    self.assertEqual(d["write_pack"], [True, True, False, False])
    self.assertFalse(decode_xpcr(0x000000f0)["active"])

  def test_read_unpack_modes_0_to_7(self):
    src = [0x0201, 0x0605, 0x0a09, 0x1e1d, 0x0000, 0x0000, 0x0000, 0x0000]
    self.assertEqual(xpcr_unpack_stream(src, 0), src)
    self.assertEqual(xpcr_unpack_stream(src, 1)[:6], [0, 0, 0, 0x0201, 0x0502, 0x0605])
    self.assertEqual(xpcr_unpack_stream(src[:4], 2), [0x1e1d] * 4)
    self.assertEqual(xpcr_unpack_stream(src, 3)[:6], [0, 0, 0, 0x0101, 0x0202, 0x0505])
    self.assertEqual(xpcr_unpack_stream(src, 4)[:5], [0x0000, 0x01, 0x02, 0x05, 0x06])
    self.assertEqual(xpcr_unpack_stream(src, 5)[:5], [0x00, 0x01, 0x02, 0x05, 0x06])
    self.assertEqual(xpcr_unpack_stream([0x0102, 0x0304, 0x0506, 0x0708], 6)[:4], [0x07, 0x2, 0x0, 0x1])
    self.assertEqual(xpcr_unpack_stream([0x9a, 0xde, 0x00, 0x00], 7), [0, -6, -7, 0])

  def test_write_pack_end_to_end(self):
    emu = make_xpcr_emu([0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17], xpcr=0x8, count=8)
    emu.trigger()
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [0x1110, 0x1312, 0x1514, 0x1716])
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + i) for i in range(4, 8)], [0, 0, 0, 0])

  def test_vmegc_regs_xpcr_and_delta(self):
    src = ".kernel k direct {\n  Agu t = { count: 7 };\n  .pe0 { .top = t; .spad = top0; }\n  .regs { .icn { .xpcr = 0x80000008; } }\n}\n"
    out = generate(src, find_blocks(src)[0])
    self.assertIn("vme_icn(XPCR, 0x80000008);", out)
    delta = register_delta({"lines": ["vme_icn(XPCR, 0x80000008);"], "secondary": set()}, {"lines": [], "secondary": set()})
    self.assertIn("vme_icn(XPCR, 0);", delta)


if __name__ == "__main__":
  unittest.main()
