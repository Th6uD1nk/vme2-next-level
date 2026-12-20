import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmee.machine import Emulator
from vmee.memory import BASE_OFFSET, BUFFER_WORDS, TOP_OFFSET
from vmee.registers import CONTEXT_WORDS, FU_OPERAND_REGISTERS, MODIFIER_A_REGISTER, MODIFIER_B_REGISTER, MODIFIER_C_REGISTER, ROUTING_REGISTERS, SWEN_REGISTER, agu_register, fu_register


def make_emulator(prim_vals, sec_vals=None, swen=0, mod_a=0, mod_b=0, mod_c=0, count=16):
  emu = Emulator()
  emu.registers[ROUTING_REGISTERS["top"]] = 0x3210
  emu.registers[ROUTING_REGISTERS["base"]] = 0x4444
  emu.registers[ROUTING_REGISTERS["write"]] = 0x3210
  emu.registers[SWEN_REGISTER] = swen
  emu.registers[MODIFIER_A_REGISTER] = mod_a
  emu.registers[MODIFIER_B_REGISTER] = mod_b
  emu.registers[MODIFIER_C_REGISTER] = mod_c
  for pe in range(4):
    for i in range(count):
      val = prim_vals[pe][i] if isinstance(prim_vals[pe], list) else prim_vals[pe]
      emu.scratchpad.write(TOP_OFFSET + pe * BUFFER_WORDS + i, val)
    emu.registers[agu_register(pe, "top", "mode")] = 0x84000000
    emu.registers[agu_register(pe, "top", "count")] = 0x00010000 | (count - 1)
    emu.registers[agu_register(pe, "write", "mode")] = 0x84060000
    emu.registers[agu_register(pe, "write", "count")] = 0x00010000 | (count - 1)
    emu.registers[fu_register(pe, "primary")] = (0x004 << 12) | ((pe * 2) << 22)
    if sec_vals is not None:
      emu.registers[fu_register(pe, "secondary")] = (0x00c << 12)
      emu.registers[FU_OPERAND_REGISTERS["secondary"] + pe * 2 + 1] = sec_vals[pe]
  return emu


def read_pe(emu, index):
  return [emu.scratchpad.read(BASE_OFFSET + pe * BUFFER_WORDS + index) for pe in range(4)]


class ModifierEmulatorTest(unittest.TestCase):
  def test_bypass_pair_and_global_routes(self):
    emu = make_emulator([1, 10, 100, 1000], mod_a=0x00)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [1, 10, 100, 1000])

    emu = make_emulator([1, 10, 100, 1000], mod_a=0x55)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [11, 11, 1100, 1100])

    emu = make_emulator([1, 10, 100, 1000], mod_a=0xaa)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [1111, 1111, 1111, 1111])

    emu = make_emulator([1, 10, 100, 1000], mod_a=0xff)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [1111, 1111, 1111, 1111])

  def test_sub_and_unit_bypass_bits(self):
    emu = make_emulator([1, 10, 100, 1000], mod_a=0x155)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [11, 0xfffffff7, 1100, 1100])

    emu = make_emulator([1, 10, 100, 1000], mod_a=0x855, mod_b=0x800)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [0xfffffff7, 11, 0xfffffc7c, 1100])

    emu = make_emulator([1, 10, 100, 1000], mod_a=0x8055)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [1, 10, 1100, 1100])

    emu = make_emulator([1, 10, 100, 1000], mod_a=0x8aa)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [1109, 1109, 1109, 1109])

  def test_bias_shift_and_clamp(self):
    emu = make_emulator([10, 20, 30, 40], mod_a=(1 << 16) | (1 << 17) | 0x55)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [15, 15, 70, 70])

    emu = make_emulator([100, 200, 100, 200], mod_a=(6 << 18) | 0x55)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [31, 31, 300, 300])

    emu = make_emulator([1, 10, 100, 1000], mod_a=(1 << 8) | (6 << 18) | (1 << 24) | 0x55)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [11, 0, 1100, 1100])

  def test_c_delays_select_and_bias(self):
    seq = [list(range(1, 17)) for _ in range(4)]
    emu = make_emulator(seq, mod_a=0x00, mod_c=(1 << 2) | (1 << 0))
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [6, 9, 6, 9])

    emu = make_emulator(seq, mod_a=0xaa, mod_c=(1 << 13) | (1 << 29) | (2 << 14))
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [20, 20, 20, 20])

  def test_swen_runs_before_modifier(self):
    emu = make_emulator([1, 10, 100, 1000], sec_vals=[2, 20, 200, 2000], swen=0xa0000000, mod_a=0x55)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [12, 12, 1200, 1200])

    emu = make_emulator([1, 10, 100, 1000], sec_vals=[2, 20, 200, 2000], swen=0xa0000000, mod_a=0xaa)
    emu.trigger()
    self.assertEqual(read_pe(emu, 8), [1212, 1212, 1212, 1212])

  def test_hold_bit29_persists_across_load_context(self):
    emu = make_emulator([1, 2, 0, 0], mod_a=(1 << 29) | 0x55, count=1)
    emu.trigger()
    self.assertEqual(read_pe(emu, 0)[0], 3)
    emu.load_context([0] * CONTEXT_WORDS)
    emu.registers[ROUTING_REGISTERS["top"]] = 0x3210
    emu.registers[ROUTING_REGISTERS["base"]] = 0x4444
    emu.registers[ROUTING_REGISTERS["write"]] = 0x3210
    emu.registers[MODIFIER_A_REGISTER] = (1 << 29) | 0x55
    for pe in range(4):
      emu.registers[agu_register(pe, "top", "mode")] = 0x84000000
      emu.registers[agu_register(pe, "top", "count")] = 0x00010000
      emu.registers[agu_register(pe, "write", "mode")] = 0x84060000
      emu.registers[agu_register(pe, "write", "count")] = 0x00010000
      emu.registers[fu_register(pe, "primary")] = (0x004 << 12) | ((pe * 2) << 22)
    emu.scratchpad.write(TOP_OFFSET, 10)
    emu.scratchpad.write(TOP_OFFSET + BUFFER_WORDS, 20)
    emu.trigger()
    self.assertEqual(read_pe(emu, 0)[0], 33)


if __name__ == "__main__":
  unittest.main()
