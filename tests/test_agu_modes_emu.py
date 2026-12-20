import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmee.agu import stream_offsets, write_offsets
from vmee.machine import Emulator
from vmee.memory import BASE_OFFSET, BUFFER_WORDS, TOP_OFFSET
from vmee.registers import ROUTING_REGISTERS, agu_register, agu_view, fu_register


def make_regs(mode, count, inner0=0, inner1=0, fmt0=0, fmt1=0, offset=0, agu="top"):
  regs = [0] * 106
  regs[ROUTING_REGISTERS["top"]] = 0x3210
  regs[ROUTING_REGISTERS["base"]] = 0x4444
  regs[ROUTING_REGISTERS["write"]] = 0x3210
  regs[agu_register(0, agu, "mode")] = 0x80000000 | (mode << 24) | (offset & 0xffff)
  regs[agu_register(0, agu, "count")] = count
  regs[agu_register(0, agu, "inner0")] = inner0
  regs[agu_register(0, agu, "inner1")] = inner1
  regs[agu_register(0, agu, "format0")] = fmt0
  regs[agu_register(0, agu, "format1")] = fmt1
  return regs


class AguModesEmulatorTest(unittest.TestCase):
  def test_all_modes_0_to_15_mask_and_aliases(self):
    count = (2 << 16) | 7
    inner0 = (3 << 16) | 3
    inner1 = (5 << 16) | 4
    expected = {}
    for mode in range(8):
      regs = make_regs(mode, count, inner0, inner1)
      offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
      expected[mode] = offsets
      if mode != 2:
        self.assertEqual(len(offsets), 8)
    self.assertEqual(expected[0], [0] * 8)
    self.assertEqual(expected[1], [(k * 5) % 5 for k in range(8)])
    self.assertEqual(expected[2], [0, 3, 6, 9])
    self.assertEqual(expected[4], [(k * 2) for k in range(8)])
    self.assertEqual(expected[6], [(k * 2) % 8 + (k * 3) % 4 for k in range(8)])
    self.assertEqual(expected[7], [(k * 2) % 8 + (k * 3) % 4 + (k * 5) % 5 for k in range(8)])
    alias_map = {8: 4, 9: 6, 10: 6, 11: 7, 12: 7, 13: 7, 14: 7, 15: 7}
    for alias, target in alias_map.items():
      regs = make_regs(alias, count, inner0, inner1)
      offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
      self.assertEqual(offsets, expected[target])

  def test_double_reverse_and_hold_zero(self):
    regs = make_regs(6, (4 << 16) | 7, (1 << 16) | 3, fmt0=0x30020000)
    offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
    self.assertEqual(offsets, [(7 - (k * 4) % 8) + (3 - k % 4) for k in range(8)])

    regs = make_regs(2, (1 << 16) | 5, (1 << 16) | 3, fmt0=0x00010000)
    offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
    self.assertEqual(offsets, [0] * 6)

  def test_format1_bitrev_modulo_mask_and_override(self):
    regs = make_regs(4, (1 << 16) | 7, fmt1=0x20030003)
    offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
    self.assertEqual(offsets, [0, 4, 2, 6, 1, 5, 3, 7])

    regs = make_regs(0xc, (3 << 16) | 7, fmt1=0x00000005)
    offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
    self.assertEqual(offsets, [(i * 3) % 5 for i in range(8)])

    regs = make_regs(4, (1 << 16) | 7, offset=0x3, fmt1=0x00400000)
    offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
    self.assertEqual(offsets, [i & 3 for i in range(8)])

    regs = make_regs(4, (1 << 16) | 7, offset=0x3, fmt0=0x00000002, fmt1=0x00600000)
    offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
    self.assertEqual(offsets, [(i + 2) & 3 for i in range(8)])

    regs = make_regs(4, (1 << 16) | 3, offset=0x5, fmt0=0x0000000a, fmt1=0x01a30000)
    offsets = [o - TOP_OFFSET for o in stream_offsets(regs, "top", 0)]
    self.assertEqual(offsets, [10, 11, 12, 13])

  def test_selective_write_enable(self):
    regs = make_regs(6, (1 << 16) | 7, inner0=(1 << 16) | 3, fmt1=0x04030000, agu="write")
    view = agu_view(regs, 0, "write")
    view["half"] = 0
    view["extended"] = False
    writes = write_offsets(0, 0, view)
    self.assertEqual([j for j, _ in writes], [3, 7])

    regs = make_regs(4, (1 << 16) | 7, fmt1=0x08030000, agu="write")
    view = agu_view(regs, 0, "write")
    view["half"] = 0
    view["extended"] = False
    writes = write_offsets(0, 0, view)
    self.assertEqual([j for j, _ in writes], [7])

  def test_bitrev_write_end_to_end(self):
    emu = Emulator()
    emu.registers[ROUTING_REGISTERS["top"]] = 0x3210
    emu.registers[ROUTING_REGISTERS["base"]] = 0x4444
    emu.registers[ROUTING_REGISTERS["write"]] = 0x3210
    emu.registers[agu_register(0, "top", "mode")] = 0x84000000
    emu.registers[agu_register(0, "top", "count")] = 0x00010007
    emu.registers[agu_register(0, "write", "mode")] = 0x84060000
    emu.registers[agu_register(0, "write", "count")] = 0x00010007
    emu.registers[agu_register(0, "write", "format1")] = 0x20030003
    emu.registers[fu_register(0, "primary")] = 0x004 << 12
    for i in range(8):
      emu.scratchpad.write(TOP_OFFSET + i, i + 10)
    emu.trigger()
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + i) for i in range(8)], [10, 14, 12, 16, 11, 15, 13, 17])


if __name__ == "__main__":
  unittest.main()
