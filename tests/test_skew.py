import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmeg.blocks import find_blocks
from vmeg.kernel import generate, register_delta
from vmee.machine import Emulator
from vmee.memory import BASE_OFFSET, BUFFER_WORDS, TOP_OFFSET
from vmee.registers import ROUTING_REGISTERS, SKEW_REGISTER, agu_register, decode_skew, fu_register


def make_skew_emu(skew, count=8):
  emu = Emulator()
  emu.registers[ROUTING_REGISTERS["top"]] = 0x3210
  emu.registers[ROUTING_REGISTERS["base"]] = 0x4444
  emu.registers[ROUTING_REGISTERS["write"]] = 0x3210
  emu.registers[SKEW_REGISTER] = skew
  for pe in range(4):
    for i in range(count):
      emu.scratchpad.write(TOP_OFFSET + pe * BUFFER_WORDS + i, (pe + 1) * 100 + i)
    emu.registers[agu_register(pe, "top", "mode")] = 0x84000000
    emu.registers[agu_register(pe, "top", "count")] = 0x00010000 | (count - 1)
    emu.registers[agu_register(pe, "write", "mode")] = 0x84060000
    emu.registers[agu_register(pe, "write", "count")] = 0x00010000 | (count - 1)
    emu.registers[fu_register(pe, "primary")] = (0x004 << 12) | ((pe * 2) << 22)
  return emu


class SkewTest(unittest.TestCase):
  def test_decode_skew(self):
    d = decode_skew(0x21000000)
    self.assertTrue(d["active"])
    self.assertEqual(d["top"]["src_idx"], 2)
    self.assertFalse(d["top"]["slots"][0]["broadcast"])
    self.assertEqual(d["top"]["slots"][2], {"broadcast": True, "src": 2, "delay": 1})
    self.assertFalse(decode_skew(0x00000000)["active"])
    self.assertFalse(decode_skew(0xc000c000)["active"])

  def test_vmee_skew_broadcast_and_delay(self):
    emu = make_skew_emu(0x21000000)
    emu.last_reads[("top", 2)] = 307
    emu.trigger()
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [100, 101, 102, 103])
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + 2 * BUFFER_WORDS + i) for i in range(4)], [307, 300, 301, 302])

    emu = make_skew_emu(0x00070000)
    emu.last_reads[("top", 0)] = 999
    emu.trigger()
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + i) for i in range(5)], [999, 999, 999, 999, 100])

  def test_vmee_skew_heterogeneous(self):
    emu = make_skew_emu(0x27653210)
    emu.trigger()
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [0, 0, 300, 301])
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + i) for i in range(4)], [0, 300, 301, 302])
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + 2 * BUFFER_WORDS + i) for i in range(4)], [0, 0, 300, 301])
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + 3 * BUFFER_WORDS + i) for i in range(4)], [400, 401, 402, 403])

  def test_vmegc_regs_skew_and_delta(self):
    src = ".kernel k direct {\n  Agu t = { count: 7 };\n  .pe0 { .top = t; .spad = top0; }\n  .regs { .icn { .skew = 0x21000000; } }\n}\n"
    out = generate(src, find_blocks(src)[0])
    self.assertIn("vme_icn(SKEW, 0x21000000);", out)
    delta = register_delta({"lines": ["vme_icn(SKEW, 0x21000000);"], "secondary": set()}, {"lines": [], "secondary": set()})
    self.assertIn("vme_icn(SKEW, 0);", delta)


if __name__ == "__main__":
  unittest.main()
