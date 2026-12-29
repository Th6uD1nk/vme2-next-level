import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmee.agu import stream_at
from vmee.dmac import BASIC_FROM_8, BASIC_TO_8, DMAC_BASE, DMAC_CONTROL, DMAC_COUNT, DMAC_GROUP_SIZE, DMAC_GROUP_STEPS, DMAC_ITERATION_STEP, DMAC_MEMORY_ADDRESS, DMAC_SCRATCHPAD_OFFSET, MEM_FROM_16, MEM_FROM_8, MEM_TO_16, MEM_TO_8
from vmee.extract import array_declarations, host_main, host_program
from vmee.fu import execute, fu_operands, opcode_entry
from vmee.host import build_program, run_program
from vmee.listing import defines, emulations, format_listing
from vmee.memory import BASE_OFFSET, BUFFER_WORDS, TOP_OFFSET
from vmee.registers import CONTEXT_WORDS, DATAPATH_BASE, FU_OPERAND_REGISTERS, ROUTING_REGISTERS, agu_register, fu_register
from vmee.run import run_emulation
from vmee.trace import replay
from vmee.machine import Emulator
from vmeg.vmecalls import wait_marker
from vmeh.extract import extract_source
from vmeemu import main as vmeemu_main


def loads(*rows):
  declarations = "".join(f"  Transfer t{n} = {{ memory: {memory}, count: {words - 1} }};\n" for n, (scope, buffer, words, offset, memory) in enumerate(rows))
  statements = "".join(f"  .load {{ .transfer = t{n}; .scope = {scope}; .offsets {{ .{buffer} = {offset}; }} }}\n" for n, (scope, buffer, words, offset, memory) in enumerate(rows))
  return declarations + statements


def dma(memory, count, destination):
  return [f"vme_dma(MEMORY, ADDR, useg_mem((u32){memory}));", f"vme_dma(ITERATION, DIMS, {count});", f"vme_dma(SPAD, OFFSET, {destination});", "vme_dma(CTRL, VALUE, 0x40);", "meCoreDMACPrimWaitTransferFinish();"]


def function(name, count):
  return f"static inline void {name}(const volatile void* memory, u32 spadOffset) {{\n" + "".join(f"  {line}\n" for line in dma("memory", count, "spadOffset")[:-1]) + "}"


class ReplayTest(unittest.TestCase):
  def test_trace_is_played_in_order(self):
    trace = "# upload\nM 0x1000 0x10 0x800001\n\nW 0x440ff010 0x40001000\nW 0x440ff014 0x1\nW 0x440ff018 0x8000\nW 0x440ff008 0x40\n"
    emulator = Emulator()
    replay(emulator, trace)
    self.assertEqual([emulator.scratchpad.read(0x8000), emulator.scratchpad.read(0x8001)], [0x10, 0xff800001])
    inside = Emulator()
    replay(inside, "W 0x440ff010 0x40001000\nW 0x440ff008 0x40\n")
    self.assertEqual(inside.warnings, [])
    outside = Emulator()
    replay(outside, "W 0x440ff010 0x40800000\nW 0x440ff008 0x40\n")
    self.assertEqual(outside.warnings, ["1 words never written are read as 0 outside the eDRAM, the first at 0x800000"])


class Recorder(Emulator):
  def __init__(self):
    super().__init__()
    self.calls = []

  def load_context(self, words):
    self.calls.append("context")

  def trigger(self):
    self.calls.append("trigger")

  def clear_local_buffer(self):
    self.calls.append("clear")

  def ring_to_scratchpad(self):
    self.calls.append("ring to scratchpad")

  def ring_to_memory(self):
    self.calls.append("ring to memory")

  def mem_to_16(self):
    self.calls.append("mem to 16")

  def mem_from_16(self):
    self.calls.append("mem from 16")

  def iterate_to_scratchpad(self):
    self.calls.append("iterate to scratchpad")

  def iterate_to_memory(self):
    self.calls.append("iterate to memory")


class ControlTest(unittest.TestCase):
  def test_each_control_value_fires_its_own_action_only(self):
    actions = {
      0x05: "context", 0x0c: "context", 0x1d: "context", 0x18: "trigger", 0x21: "clear",
      0x40: "ring to scratchpad", 0x48: "ring to memory", 0x52: "mem to 16", 0x5a: "mem from 16",
      0x50: "iterate to scratchpad", 0x58: "iterate to memory",
    }
    nothing = [0x00, 0x02, 0x03, 0x04, 0x08, 0x20, 0x28, 0x42, 0x45, 0x4d, 0x54, 0x5d]
    for value in list(actions) + nothing:
      emulator = Recorder()
      emulator.put_memory(0x1000, [0] * CONTEXT_WORDS)
      emulator.write(0x440ff010, 0x40001000)
      emulator.write(0x440ff008, value)
      self.assertEqual(emulator.calls, [actions[value]] if value in actions else [], hex(value))


SAMPLE_KERNEL_TRACE = (
    "W 0x440ff008 0x3\n"
    "W 0x440f8070 0x0\n"
    "W 0x440f8078 0x0\n"
    "W 0x440f8074 0x4440\n"
    "W 0x440f8000 0x2010380\n"
    "W 0x440f8010 0x407c000\n"
    "W 0x440f8040 0x7fffff\n"
    "W 0x440f8044 0x0\n"
    "W 0x440f8004 0x12010380\n"
    "W 0x440f8014 0x447c000\n"
    "W 0x440f8048 0x7fffff\n"
    "W 0x440f804c 0x0\n"
    "W 0x440f8008 0x22010380\n"
    "W 0x440f8018 0x487c000\n"
    "W 0x440f8050 0x7fffff\n"
    "W 0x440f8054 0x0\n"
    "W 0x440f800c 0x32010380\n"
    "W 0x440f801c 0x4c7c000\n"
    "W 0x440f8058 0x7fffff\n"
    "W 0x440f805c 0x0\n"
    "W 0x440f8084 0x84000000\n"
    "W 0x440f8088 0x1000f\n"
    "W 0x440f809c 0x84000020\n"
    "W 0x440f80a0 0x1000f\n"
    "W 0x440f80b4 0x84090000\n"
    "W 0x440f80b8 0x1000f\n"
    "W 0x440f806c 0xf0000000\n"
    "W 0x440ff008 0x18\n"
    "W 0x440ff000 0x88\n"
)

SAMPLE_REGISTERS = {
  0: 0x02010380, 1: 0x12010380, 2: 0x22010380, 3: 0x32010380,
  4: 0x0407c000, 5: 0x0447c000, 6: 0x0487c000, 7: 0x04c7c000,
  0x10: 0x7fffff, 0x12: 0x7fffff, 0x14: 0x7fffff, 0x16: 0x7fffff,
  0x1b: 0xf0000000, 0x1d: 0x4440, 0x21: 0x84000000, 0x22: 0x0001000f,
  0x27: 0x84000020, 0x28: 0x0001000f, 0x2d: 0x84090000, 0x2e: 0x0001000f,
}


class SampleTest(unittest.TestCase):
  def test_kernel_trace_gives_the_registers_of_the_sample(self):
    emulator = Emulator()
    replay(emulator, SAMPLE_KERNEL_TRACE)
    expected = [SAMPLE_REGISTERS.get(index, 0) for index in range(len(emulator.registers))]
    self.assertEqual(emulator.registers, expected)
    self.assertEqual(emulator.active, expected)

  def test_sample_results_in_the_base_buffers(self):
    tops = [[0x10 * (n + 1) + i for i in range(16)] for n in range(4)]
    base0 = [0x01, 0x10, 0x01, 0x800001, 0x01, 0x20, 0x01, 0x800001, 0x01, 0x30, 0x01, 0x800001, 0x01, 0x40, 0x01, 0x800001]
    emulator = Emulator()
    for n in range(4):
      emulator.scratchpad.transfer(TOP_OFFSET + n * BUFFER_WORDS, tops[n])
    emulator.scratchpad.transfer(BASE_OFFSET + 32, base0)
    replay(emulator, SAMPLE_KERNEL_TRACE)
    signed = [word - 0x1000000 if word & 0x800000 else word for word in base0]
    for pe in range(4):
      expected = [max(0, min(0x7fffff, max(-64, min(63, tops[pe][i] + signed[i])))) for i in range(16)]
      got = [emulator.scratchpad.read(BASE_OFFSET + pe * BUFFER_WORDS + i) for i in range(16)]
      self.assertEqual(got, expected, f"base{pe}")


class MacTest(unittest.TestCase):
  def stream(self, opcode, k, b, backs, fronts):
    fu = {"opcode": opcode, "sat": 0, "round": 0, "k": k}
    state = {}
    out = []
    previous = None
    for back, front in zip(backs, fronts):
      previous = execute(fu, back, front, 0, b, previous, state)
      out.append(previous)
    return out

  def test_inner_product_is_a_running_sum_and_bias_is_added_to_each_output(self):
    self.assertEqual(self.stream(0x240, 0, 0, [1, 1, 1, 1], [1, 1, 1, 1]), [1, 2, 3, 4])
    self.assertEqual(self.stream(0x240, 0, 1, [1, 1, 1, 1], [1, 1, 1, 1]), [2, 3, 4, 5])
    self.assertEqual(self.stream(0x240, 1, 0, [1, 2, 3], [2, 2, 2]), [1, 3, 6])

  def test_acc_shift_starts_with_bias_then_adds_the_previous_result(self):
    self.assertEqual(self.stream(0x250, 1, 20, [4, 6, 8, 10], [0, 0, 0, 0]), [12, 15, 19, 24])


class RingTest(unittest.TestCase):
  def test_ring_cycles_over_inner_count_whatever_the_agu_count(self):
    emulator = Emulator()
    emulator.active[:] = [0] * 106
    emulator.scratchpad.transfer(TOP_OFFSET, [0x100 + i for i in range(8)])
    emulator.active[28] = 0x4440
    emulator.active[agu_register(0, "top", "mode")] = 0x84000000
    emulator.active[agu_register(0, "top", "count")] = 0x10000 | 15
    emulator.active[agu_register(0, "top", "inner0")] = (3 << 16) | 1
    emulator.active[agu_register(0, "top", "format0")] = 0x20000
    self.assertEqual([stream_at(emulator, "top", 0, cycle, {}) for cycle in range(10)], [0x100, 0x101, 0x102, 0x103] * 2 + [0x100, 0x101])


class Mode2Test(unittest.TestCase):
  def play(self, count, inner0, format0, cycles):
    emulator = Emulator()
    emulator.active[:] = [0] * 106
    emulator.scratchpad.transfer(TOP_OFFSET, [0x100 + i for i in range(32)])
    emulator.active[28] = 0x4440
    emulator.active[agu_register(0, "top", "mode")] = 0x82000000
    emulator.active[agu_register(0, "top", "count")] = count
    emulator.active[agu_register(0, "top", "inner0")] = inner0
    emulator.active[agu_register(0, "top", "format0")] = format0
    return [stream_at(emulator, "top", 0, cycle, {}) for cycle in range(cycles)], emulator.warnings

  def test_a_ring_is_read_until_the_range_and_the_ring_end_together_then_the_last_word_is_held(self):
    self.assertEqual(self.play(0x10000 | 7, (2 << 16) | 6, 0x20000, 10), ([0x100, 0x102, 0x104, 0x106] * 2 + [0x106] * 2, []))
    self.assertEqual(self.play(0x10000 | 5, (1 << 16) | 3, 0x20000, 14), ([0x100, 0x101, 0x102, 0x103] * 3 + [0x103] * 2, []))

  def test_without_the_ring_token_the_reads_are_linear_and_without_inner0_the_first_word_is_read(self):
    self.assertEqual(self.play(0x10000 | 3, (1 << 16) | 3, 0, 6), ([0x100, 0x101, 0x102, 0x103, 0x103, 0x103], []))
    self.assertEqual(self.play(0x10000 | 3, 0, 0x20000, 3), ([0x100] * 3, []))

  def test_the_parent_step_divides_the_count(self):
    self.assertEqual(self.play(0x20000 | 14, (1 << 16) | 3, 0x20000, 10), ([0x100, 0x101, 0x102, 0x103] * 2 + [0x103] * 2, []))

  def test_what_the_psp_does_not_like_or_what_is_not_measured_is_played_with_a_warning(self):
    cases = (
      (0x10000 | 7, (2 << 16) | 3, 0x20000, "inner0 count 3 with the step 2"),
      (0x20000 | 7, (1 << 16) | 3, 0x20000, "count 7 with the step 2"),
      (0x10000 | 7, (2 << 16) | 6, 0, "no ring with a step other than 1"),
      (0x10000 | 7, (1 << 16) | 3, 0x20000 | 0x10000000, "reverses the order in the mode 2"),
      (0, (1 << 16) | 3, 0x20000, "step 0"),
    )
    for count, inner0, format0, expected in cases:
      words, warnings = self.play(count, inner0, format0, 4)
      self.assertEqual(len(words), 4)
      self.assertTrue(any(expected in warning for warning in warnings), (expected, warnings))
    words, _ = self.play(0x10000 | 7, (2 << 16) | 3, 0x20000, 6)
    self.assertEqual(words, [0x100, 0x102, 0x100, 0x102, 0x100, 0x102])


class SyncTest(unittest.TestCase):
  def run_kernel(self, sync):
    emulator = Emulator()
    registers = emulator.registers
    registers[:] = [0] * 106
    registers[28], registers[29], registers[30] = 0x4400, 0x4440, 0x3210
    registers[fu_register(0, "primary")] = (2 << 27) | (0x010 << 12)
    registers[fu_register(1, "primary")] = (4 << 27) | (8 << 22) | (0x010 << 12)
    for pe, agu, mode, count in ((0, "top", 0x84000000, 7), (0, "base", 0x84000000, 11), (0, "write", 0x84000000, 14), (1, "write", 0x84060000, 11)):
      registers[agu_register(pe, agu, "mode")] = mode
      registers[agu_register(pe, agu, "count")] = 0x10000 | count
    registers[agu_register(0, "write", "format0")] = 1
    registers[agu_register(0, "write", "format1")] = 0x200000 if sync else 0
    emulator.scratchpad.transfer(TOP_OFFSET, [1, 2, 3, 4, 5, 6, 7, 8])
    emulator.scratchpad.transfer(TOP_OFFSET + BUFFER_WORDS, [100] * 8)
    emulator.trigger()
    return [emulator.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + i) for i in range(12)]

  def test_written_words_are_seen_by_a_later_fu_only_with_the_end_token(self):
    self.assertEqual(self.run_kernel(True), [0] * 7 + [101, 102, 103, 104, 105])
    self.assertEqual(self.run_kernel(False), [0] * 12)

  def run_extended(self, sync):
    emulator = Emulator()
    registers = emulator.registers
    registers[:] = [0] * 106
    registers[ROUTING_REGISTERS["top"]] = 0x4410
    registers[ROUTING_REGISTERS["base"]] = 0x3210
    registers[ROUTING_REGISTERS["write"]] = 0x8818
    registers[fu_register(0, "primary")] = (0 << 27) | (0x024 << 12)
    registers[fu_register(1, "primary")] = (12 << 27) | (2 << 22) | (0x010 << 12)
    for pe, agu, mode, count in ((0, "top", 0x84000000, 7), (1, "top", 0x84000000, 11), (2, "base", 0x84000000, 11), (0, "write", 0x84000000 | 4096, 14), (1, "write", 0x84060000, 11)):
      registers[agu_register(pe, agu, "mode")] = mode
      registers[agu_register(pe, agu, "count")] = 0x10000 | count
    registers[agu_register(0, "write", "format0")] = 1
    registers[agu_register(0, "write", "format1")] = 0x200000 if sync else 0
    emulator.scratchpad.transfer(TOP_OFFSET, [1, 2, 3, 4, 5, 6, 7, 8])
    emulator.scratchpad.transfer(TOP_OFFSET + BUFFER_WORDS, [100] * 12)
    emulator.trigger()
    return [emulator.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + i) for i in range(12)]

  def test_extended_mode_write_sync_respects_end_token(self):
    self.assertEqual(self.run_extended(True), [100] * 7 + [101, 102, 103, 104, 105])
    self.assertEqual(self.run_extended(False), [100] * 12)


class IterationTest(unittest.TestCase):
  def test_groups_on_the_way_in_and_gap_on_the_way_out(self):
    emulator = Emulator()
    emulator.put_memory(0x1000, list(range(1, 9)))
    for offset, value in ((0x10, 0x1000), (0x14, 0x70000), (0x18, 0x8000), (0x20, 4), (0x24, 3), (0x28, 0x100001), (0x08, 0x50)):
      emulator.write(0x440ff000 + offset, value)
    words = [emulator.scratchpad.read(0x8000 + i) for i in range(32)]
    self.assertEqual(words[:4] + words[16:20], list(range(1, 9)))
    self.assertEqual(sum(1 for word in words if word), 8)
    for offset, value in ((0x10, 0x2000), (0x14, 0x1000f), (0x18, 0x8000), (0x24, 0), (0x28, 0), (0x08, 0x58)):
      emulator.write(0x440ff000 + offset, value)
    self.assertEqual(emulator.get_memory(0x2000, 2), [1, 5])

  def test_the_memory_is_stepped_by_the_iteration_step_and_a_step_that_is_not_a_word_multiple_is_refused(self):
    emulator = Emulator()
    emulator.put_memory(0x1000, list(range(10, 18)))
    for offset, value in ((0x10, 0x1000), (0x14, 0x30000), (0x18, 0x8000), (0x20, 8), (0x24, 0), (0x28, 0), (0x08, 0x50)):
      emulator.write(0x440ff000 + offset, value)
    self.assertEqual([emulator.scratchpad.read(0x8000 + i) for i in range(4)], [10, 12, 14, 16])
    for offset, value in ((0x10, 0x2000), (0x14, 0x30000), (0x18, 0x8000), (0x08, 0x58)):
      emulator.write(0x440ff000 + offset, value)
    self.assertEqual(emulator.get_memory(0x2000, 4, 8), [10, 12, 14, 16])
    emulator.write(0x440ff000 + 0x20, 6)
    with self.assertRaises(ValueError):
      emulator.write(0x440ff000 + 0x08, 0x50)

  def test_a_step_of_0_repeats_the_transfer_in_one_stream_through_the_groups(self):
    emulator = Emulator()
    emulator.put_memory(0x1000, list(range(100, 108)))
    for offset, value in ((0x10, 0x1000), (0x14, (1 << 16) | 7), (0x18, 0x8000), (0x20, 0), (0x24, 3), (0x28, (2 << 16) | 1), (0x08, 0x50)):
      emulator.write(0x440ff000 + offset, value)
    self.assertEqual([emulator.scratchpad.read(0x8000 + i) for i in range(10)], [100, 101, 104, 105, 100, 101, 104, 105, 106, 107])

  def test_a_step_of_0_is_refused_with_a_store_and_with_a_stream_that_is_not_whole_groups(self):
    emulator = Emulator()
    emulator.put_memory(0x1000, list(range(100, 108)))
    for offset, value in ((0x10, 0x1000), (0x14, (1 << 16) | 4), (0x18, 0x8000), (0x20, 0), (0x24, 2), (0x28, (1 << 16) | 1)):
      emulator.write(0x440ff000 + offset, value)
    with self.assertRaises(ValueError):
      emulator.write(0x440ff000 + 0x08, 0x50)
    emulator.write(0x440ff000 + 0x24, 0)
    with self.assertRaises(ValueError):
      emulator.write(0x440ff000 + 0x08, 0x58)

  def test_the_four_stage_transfers_of_the_fft_give_the_legs_of_its_readme(self):
    legs = {
      8: ([0, 1, 2, 3, 4, 5, 6, 7], [8, 9, 10, 11, 12, 13, 14, 15]),
      4: ([0, 1, 2, 3, 8, 9, 10, 11], [4, 5, 6, 7, 12, 13, 14, 15]),
      2: ([0, 1, 4, 5, 8, 9, 12, 13], [2, 3, 6, 7, 10, 11, 14, 15]),
      1: ([0, 2, 4, 6, 8, 10, 12, 14], [1, 3, 5, 7, 9, 11, 13, 15]),
    }
    for stride, (upper, lower) in legs.items():
      emulator = Emulator()
      emulator.put_memory(0x1000, [100 + i for i in range(16)] + [0] * 16)
      for offset, value in ((0x10, 0x1000), (0x14, (1 << 16) | (15 + stride)), (0x18, 0x8000), (0x20, 0), (0x24, 2 * stride - 1), (0x28, (stride << 16) | 1), (0x08, 0x50)):
        emulator.write(0x440ff000 + offset, value)
      zone = [emulator.scratchpad.read(0x8000 + i) for i in range(16 + stride)]
      self.assertEqual(zone[:8], [100 + i for i in upper])
      self.assertEqual(zone[8 + stride:16 + stride], [100 + i for i in lower])


def fu_of(opcode):
  return {"front": "TOP_0", "back": "BASE_0", "opcode": opcode, "sat": 0, "round": 0, "k": 0}


def cut24(value):
  value &= 0xffffff
  return value - (1 << 24) if value >= 1 << 23 else value


class OperandRegistersTest(unittest.TestCase):
  def test_the_registers_a_and_b_of_a_fu_are_read_on_24_bits_as_signed_numbers(self):
    first = FU_OPERAND_REGISTERS["primary"]
    registers = [0] * (first + 2)
    registers[first], registers[first + 1] = 0xffffff, 0xff000003
    self.assertEqual(fu_operands(registers, 0, "primary"), (-1, 3))
    registers[first], registers[first + 1] = 0x800000, 0x7fffff
    self.assertEqual(fu_operands(registers, 0, "primary"), (-0x800000, 0x7fffff))
    registers[first], registers[first + 1] = 0xffffffff, 0x01000000
    self.assertEqual(fu_operands(registers, 0, "primary"), (-1, 0))


class SubtractionOnThePspTest(unittest.TestCase):
  def test_the_subtractions_give_the_words_read_on_the_psp(self):
    top, base = (741455, -741455), (741454, 741455)
    for opcode, registers, wanted in (
      (0x034, {"a": 7}, (8, -1482903)),
      (0x048, {"b": 7}, (735663, -747247)),
      (0x048, {"b": -7}, (6498639, 5015601)),
      (0x050, {"b": 2}, (-556092, 926818)),
    ):
      with self.subTest(opcode=hex(opcode), registers=registers):
        found = tuple(cut24(execute(fu_of(opcode), base[i], top[i], registers.get("a", 0), registers.get("b", 0))) for i in range(2))
        self.assertEqual(found, wanted)


def rounded_fu(opcode, k, round_):
  return {"front": "TOP_0", "back": "BASE_0", "opcode": opcode, "sat": 0, "round": round_, "k": k}


class RoundOnThePspTest(unittest.TestCase):
  def test_the_bit_rounds_the_shift_of_an_addition_a_subtraction_and_a_product_as_the_psp_does(self):
    for opcode, k, back, front, off, on in (
      (0x010, 1, 0, 1, 0, 1),
      (0x010, 1, 0, -1, -1, 0),
      (0x010, 2, 0, -2, -1, 0),
      (0x010, 8, 0, 128, 0, 1),
      (0x010, 8, 0, -128, -1, 0),
      (0x018, 1, 741454, 741455, 0, 1),
      (0x200, 4, 1, 8, 0, 1),
      (0x220, 20, -7, 0x80000, -4, -3),
      (0x010, 0, 0, 5, 5, 5),
      (0x018, 0, 0, 5, 5, 5),
    ):
      with self.subTest(opcode=hex(opcode), k=k, back=back, front=front):
        self.assertEqual(execute(rounded_fu(opcode, k, 0), back, front), off)
        self.assertEqual(execute(rounded_fu(opcode, k, 1), back, front), on)

  def test_the_bit_changes_nothing_on_the_three_subtractions_and_is_refused_where_it_is_not_known(self):
    for opcode, a, b in ((0x034, 7, 0), (0x048, 0, 7), (0x050, 0, 2)):
      with self.subTest(opcode=hex(opcode)):
        self.assertEqual(execute(rounded_fu(opcode, 1, 1), 741454, 741455, a, b), execute(rounded_fu(opcode, 1, 0), 741454, 741455, a, b))
    for opcode in (0x0c0, 0x024, 0x07c, 0x240):
      with self.subTest(opcode=hex(opcode)):
        with self.assertRaisesRegex(ValueError, "rounding bit of the opcode"):
          opcode_entry(rounded_fu(opcode, 1, 1))
        opcode_entry(rounded_fu(opcode, 1, 0))


class ListingTest(unittest.TestCase):
  def test_only_the_emulated_kernels_are_listed_with_their_buffers(self):
    text = (
      "volatile Buffer a[4];\n"
      ".kernel other direct {\n" + loads(("global", "top1", 4, 0, "a")) + "}\n"
      "@emulate \"first\"\n"
      ".kernel k direct {\n" + loads(("global", "top0", 4, 0, "a"), ("global", "base2", 2, "OFFSET", "a")) + "}\n"
    )
    self.assertEqual(emulations(text), [{
      "id": "first", "kernel": "k", "kernels": ["k"], "steps": [("k", ("config", "exec"))], "pairs": [[]], "memories": [None], "after": [[]], "bodies": [[]], "modes": {"k": "direct"}, "form": "mark", "mode": "direct", "first": 7, "last": 12, "local": [], "declared": {"global": {"a"}, "local": set()},
      "global": [("TOP_0", 4, "", "a", 10, False), ("BASE_2", 2, "OFFSET", "a", 11, False)],
      "definitions": [function("kT0Load", 3), function("kT1Load", 1)],
      "variables": [],
      "stores": {"global": [], "local": []},
    }])


  def test_defines_with_continuation_comment_and_arguments(self):
    text = "#define A 1\n#define B (x + 1) // note\n#define F(x) ((x) * 2)\n#define L a + \\\n  b /* c */\n#define E\n#include <x.h>\nint y = 1; // #define NOT 3\n"
    self.assertEqual(defines(text), [("A", "1"), ("B", "(x + 1)"), ("F(x)", "((x) * 2)"), ("L", "a + b"), ("E", "")])


  def test_overlap_is_marked_on_the_second_link_of_the_same_kernel_only(self):
    text = (
      "#define OFF 8\n"
      "@emulate \"one\"\n.kernel k direct {\n" + loads(("global", "top0", 16, 0, "a"), ("global", "top0", 16, "OFF", "b"), ("global", "top1", 4, 40, "c"), ("global", "top1", 4, "UNKNOWN", "d")) + "}\n"
      "@emulate \"two\"\n.kernel m direct {\n" + loads(("global", "top0", 16, 0, "a")) + "}\n"
      "Buffer a[4], b[4], c[4], d[4];\n"
    )
    lines = format_listing(emulations(text), defines(text), full=True).splitlines()
    marked = [line for line in lines if "overlaps" in line]
    self.assertEqual(marked, ["  TOP_0   global  at 8  16 words  from b  <-- overlaps TOP_0 at 0 (words 8-15)"])


  def test_a_number_of_words_that_is_a_text_is_shown_and_noted_only_when_it_can_be_computed(self):
    emulation = {
      "id": "e", "kernel": "k", "first": 1, "last": 2, "declared": {"global": {"a"}, "local": set()},
      "global": [
        ("TOP_0", "(HEADER + 1)", "", "a", 3, False),
        ("TOP_0", 16, "", "a", 4, False),
        ("TOP_1", "(63 + 1)", "4", "a", 5, False),
        ("TOP_1", 16, "8", "a", 6, False),
        ("TOP_2", "(2048 + 1)", "", "a", 7, False),
      ],
      "local": [], "stores": {"global": [], "local": []},
    }
    lines = format_listing([emulation], []).splitlines()
    self.assertEqual(lines[2:7], [
      "    TOP_0   (HEADER + 1) words  from a",
      "    TOP_0   16 words  from a",
      "    TOP_1   (63 + 1) words  at 4  from a",
      "    TOP_1   16 words  at 8  from a  <-- overlaps TOP_1 at 4 (words 8-23)",
      "    TOP_2   (2048 + 1) words  from a  <-- goes past the end of the buffer (0x800 words)",
    ])

  def test_an_array_without_buffer_declaration_is_marked_and_extern_counts(self):
    text = "extern Buffer a[4];\n@emulate \"one\"\n.kernel k direct {\n" + loads(("global", "top0", 4, 0, "a"), ("global", "top1", 4, 0, "nothere")) + "}\n"
    lines = format_listing(emulations(text), [], full=True).splitlines()
    self.assertEqual(lines[1:3], ["  TOP_0   global  at 0  4 words  from a", "  TOP_1   global  at 0  4 words  from nothere  <-- 'nothere' is not declared with Buffer"])


  def test_an_offset_name_without_define_is_marked(self):
    text = "#define KNOWN 8\n@emulate \"one\"\n.kernel k direct {\n" + loads(("global", "top0", 4, "KNOWN", "a"), ("global", "top1", 4, "(KNOWN + MISSING)", "a"), ("global", "top2", 4, "0x28", "a")) + "}\nBuffer a[4];\n"
    lines = format_listing(emulations(text), defines(text), full=True).splitlines()
    self.assertEqual([line for line in lines if "<--" in line], ["  TOP_1   global  at (8 + MISSING)  4 words  from a  <-- 'MISSING' has no #define in this file"])


class ExtractTest(unittest.TestCase):
  def test_arrays_of_the_links_with_two_in_one_statement_extern_and_local(self):
    text = (
      "extern Buffer ex[16];\n"
      "volatile Buffer a[2] = { 1, 2 }, b[3];\n"
      "@emulate \"one\"\n.kernel k direct {\n"
      + loads(("global", "top0", 2, 0, "a"), ("global", "top1", 3, 0, "b"), ("global", "top2", 16, 0, "ex"), ("local", "top3", 4, 0, "x")) +
      "}\n"
      "@kernel k config | exec\nvoid f() {\n  Buffer x[4] = { 5, 6, 7, 8 };\n}\n"
    )
    found = array_declarations(text, "one")
    self.assertEqual([(d["where"], d["names"], d["extern"], d["text"]) for d in found], [
      ("global", ["a", "b"], False, "volatile Buffer a[2] = { 1, 2 }, b[3];"),
      ("global", ["ex"], True, "extern Buffer ex[16];"),
      ("local", ["x"], False, "Buffer x[4] = { 5, 6, 7, 8 };"),
    ])
    with self.assertRaises(ValueError):
      array_declarations(text, "missing")

  def test_arrays_of_the_links_come_from_the_other_files(self):
    text = "extern Buffer ex[2];\n@emulate \"one\"\n.kernel k direct {\n" + loads(("global", "top0", 2, 0, "ex"), ("global", "top1", 2, 0, "absent"), ("local", "top2", 4, 0, "x")) + "}\n"
    arrays = "volatile Buffer ex[2] = { 1, 2 };\nvolatile Buffer absent[2] = { 3, 4 };\n"
    function = "@kernel k config | exec\nvoid f() {\n  Buffer x[4] = { 5, 6, 7, 8 };\n}\n"
    found = array_declarations(text, "one", [arrays, function])
    self.assertEqual([(d["where"], d["names"], d["extern"], d["text"]) for d in found], [
      ("global", ["ex"], False, "volatile Buffer ex[2] = { 1, 2 };"),
      ("global", ["absent"], False, "volatile Buffer absent[2] = { 3, 4 };"),
      ("local", ["x"], False, "Buffer x[4] = { 5, 6, 7, 8 };"),
    ])
    self.assertEqual([d["origin"] for d in found], [arrays, arrays, function])


BLOCK = (
  "volatile Buffer src[16];\n"
  "volatile Memory stage[2];\n"
  ".kernel m memory {\n  .params { int n; }\n" + loads(("global", "top0", 16, 0, "src")) + "}\n"
  ".kernel d direct {\n}\n"
  "void meLibOnProcess(void) {\n"
  "  @emulate \"blk\" {\n"
  "    @kernel m build {\n      .params = { n: 5 };\n      .memory = stage[1];\n    }\n"
  "    @kernel d config | exec {\n    }\n"
  "    @kernel m config {\n      .memory = stage[1];\n    }\n"
  "  }\n"
  "}\n"
)


BODY = (
  "volatile Buffer a[16];\n"
  "volatile Buffer b[16];\n"
  ".kernel k direct {\n"
  "  Transfer in = { memory: a, count: 15 };\n"
  "  .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n"
  "}\n"
  "void meLibOnProcess(void) {\n"
  "  @emulate \"body\" {\n"
  "    @kernel k config {\n"
  "      Transfer out = { memory: b, count: 15 };\n"
  "      .store { .transfer = out; .scope = global; .offsets { .base0 = 0; } }\n"
  "    }\n"
  "    @kernel k exec {\n"
  "    }\n"
  "  }\n"
  "}\n"
)


def main_calls(text, identifier):
  structure = ("if (", "}", "vmegLoadArrays(", "vmegBindPointers(", "hwTraceMuted()", "vmeLibEnable();", "vmeLibWipe();", "vmeLibDisable();")
  lines = [line.strip() for line in host_main(text, identifier).splitlines()]
  return [line for line in lines[lines.index("vmegFixArrays();") + 1:] if not line.startswith(structure) and line != "return 0;"]


CHAIN = (
  "volatile Buffer input[4] = { 1, 2, 3, 4 };\n"
  "volatile Buffer middle[4];\n"
  ".kernel first direct {\n"
  "  Int count = 4 - 1;\n"
  "  Transfer in = { memory: input, count };\n"
  "  Transfer out = { memory: middle, count };\n"
  "  .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n"
  "  Agu top = { count };\n"
  "  Agu write = { count, cyc: auto };\n"
  "  .pe0 { .top = top; .write = write; .spad = top0 + top0; }\n"
  "  .store { .transfer = out; .scope = global; .offsets { .base0 = 0; } }\n"
  "}\n"
  ".kernel second direct {\n"
  "  Int count = 4 - 1;\n"
  "  Transfer back = { memory: middle, count };\n"
  "  .load { .transfer = back; .scope = global; .offsets { .top0 = 0; } }\n"
  "  Agu top = { count };\n"
  "  Agu write = { count, cyc: auto };\n"
  "  .pe0 { .top = top; .write = write; .spad = top0 + top0; }\n"
  "}\n"
  "void meLibOnProcess(void) {\n"
  "  @emulate \"chain\" {\n"
  "    @kernel first config | exec {\n    }\n"
  "    @kernel second config | exec {\n    }\n"
  "  }\n"
  "}\n"
)


class EmulationBlockTest(unittest.TestCase):
  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_the_arrays_of_the_host_program_have_fixed_addresses_written_in_the_trace(self):
    for _ in range(2):
      with tempfile.TemporaryDirectory() as folder:
        trace = run_program(build_program(host_program(BODY, "body"), folder))
      self.assertEqual([line for line in trace.splitlines() if line.startswith("# array")], ["# array a 0x8800000 16", "# array b 0x8800040 16"])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_the_steps_of_the_host_program_run_one_after_the_other_as_the_whole_program_does(self):
    def events(trace):
      return [line for line in trace.splitlines() if not line.startswith("# array")]
    with tempfile.TemporaryDirectory() as folder:
      executable = build_program(host_program(BODY, "body"), folder)
      whole = events(run_program(executable))
      first = events(run_program(executable, ("0",)))
      second = events(run_program(executable, ("1",)))
    self.assertEqual(first + second, whole)
    self.assertIn("W 0x440ff000 0x80", first)
    self.assertNotIn("W 0x440ff000 0x80", second)

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_the_arrays_given_in_a_file_are_the_content_that_the_calls_read(self):
    with tempfile.TemporaryDirectory() as folder:
      executable = build_program(host_program(BODY, "body"), folder)
      path = os.path.join(folder, "arrays.txt")
      with open(path, "w") as f:
        f.write("a " + " ".join("%x" % (0x100 + i) for i in range(16)) + "\n")
      given = run_program(executable, ("0", path)).splitlines()
      declared = run_program(executable, ("0",)).splitlines()
    self.assertIn("M 0x8800000 " + " ".join("0x%x" % (0x100 + i) for i in range(16)), given)
    self.assertIn("M 0x8800000 " + " ".join("0x0" for _ in range(16)), declared)

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_step_finds_the_contexts_built_by_the_earlier_steps(self):
    def events(trace):
      return [line for line in trace.splitlines() if not line.startswith("# array")]
    with tempfile.TemporaryDirectory() as folder:
      executable = build_program(host_program(BLOCK, "blk"), folder)
      steps = [events(run_program(executable, (str(index),))) for index in range(3)]
      whole = events(run_program(executable))
    self.assertEqual(steps[0] + steps[1] + steps[2], whole)
    context = [line for line in steps[2] if line.startswith("M 0xa")][0].split()[2:]
    self.assertTrue(any(int(word, 16) for word in context))

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_store_of_a_call_is_what_the_load_of_the_next_call_reads(self):
    emulator = run_emulation(CHAIN, "chain")
    self.assertEqual([emulator.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [4, 8, 12, 16])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_block_of_one_call_gives_what_the_whole_program_gives(self):
    single = CHAIN.replace("    @kernel second config | exec {\n    }\n", "")
    emulator = run_emulation(single, "chain")
    self.assertEqual([emulator.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [2, 4, 6, 8])
    self.assertEqual([emulator.memory[0x08800040 + 4 * i] for i in range(4)], [2, 4, 6, 8])

  def test_each_call_does_its_own_load_and_the_statements_of_the_body_come_after_its_calls(self):
    wait = "meCoreDMACPrimWaitTransferFinish();"
    self.assertEqual(main_calls(BODY, "body"), [
      "kInLoad(a, VME_TOP_BUFF0_WOFF);", wait, "vmeLibSetFlow(VME_DEFAULT);", "k();",
      "meLibOnProcessOutStore(b, VME_BASE_BUFF0_WOFF);", wait,
      "kInLoad(a, VME_TOP_BUFF0_WOFF);", wait, "vmeLibTrigger();", "meCoreDMACPrimWaitVMEFinish();",
    ])

  def test_the_emulator_plays_the_calls_of_the_block_with_their_values_and_their_memory(self):
    self.assertEqual(main_calls(BLOCK, "blk"), ["mBuild((void*)stage[1], 5);", "vmeLibStart();", "d();", "vmeLibFinish();", "mT0Load(src, VME_TOP_BUFF0_WOFF);", "meCoreDMACPrimWaitTransferFinish();", "vmeLibLoadCustomContext((void*)stage[1]);"])
    self.assertIn("volatile u32 __attribute__((aligned(64))) stage[2][VME_CONTEXT_WORD_COUNT];", host_program(BLOCK, "blk"))

  def test_vmeh_writes_the_statements_of_the_body_of_a_call_before_the_fill(self):
    text = BODY.replace("    @kernel k exec {\n    }\n", "    @kernel k exec {\n      Transfer back = { memory: b, count: 15 };\n      .store { .transfer = back; .scope = global; .offsets { .base1 = 0; } }\n    }\n")
    expected = (
      "  @kernel k config {\n    Transfer out = { memory: b, count: 15 };\n    .store { .transfer = out; .scope = global; .offsets { .base0 = 0; } }\n  }\n"
      "  @kernel k exec {\n    Transfer back = { memory: b, count: 15 };\n    .store { .transfer = back; .scope = global; .offsets { .base1 = 0; } }\n    vmeDebugFillWith(VME_BASE_BUFFERS);\n  }\n"
    )
    self.assertIn(expected, extract_source(text, "body"))

  def test_vmeh_writes_the_calls_of_the_block_and_the_fill_in_the_last_one(self):
    source = extract_source(BLOCK, "blk")
    expected = (
      "void meLibOnProcess(void) {\n"
      "  @kernel m build {\n    .params = { n: 5 };\n    .memory = stage[1];\n  }\n"
      "  @kernel d config | exec {\n  }\n"
      "  @kernel m config {\n    .memory = stage[1];\n    vmeDebugFillWith(VME_BASE_BUFFERS);\n  }\n"
    )
    self.assertIn(expected, source)
    self.assertIn("volatile Memory stage[2];", source)
    marked = "@emulate \"mk\"\n.kernel m memory {\n}\n"
    self.assertIn("@kernel m build | config | exec {", extract_source(marked, "mk"))



USE_FILE = CHAIN.replace("volatile Buffer middle[4];\n", "volatile Buffer middle[4];\nvolatile Buffer other[4] = { 10, 20, 30, 40 };\nvolatile Buffer spare[4];\nvolatile Buffer small[2];\n")


class UseTest(unittest.TestCase):
  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_load_reads_the_array_given_in_place_of_the_one_it_names(self):
    emulator = run_emulation(USE_FILE, "chain", uses=[("input", "other")])
    self.assertEqual([emulator.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [40, 80, 120, 160])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_store_goes_to_the_array_given_in_place_and_the_next_load_reads_it_there(self):
    emulator = run_emulation(USE_FILE, "chain", uses=[("middle", "spare")])
    self.assertEqual([emulator.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [4, 8, 12, 16])
    self.assertEqual([emulator.memory[0x08800080 + 4 * i] for i in range(4)], [2, 4, 6, 8])
    self.assertNotIn(0x08800040, emulator.memory)

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_an_array_that_is_not_used_does_not_exist_or_has_another_size_is_refused(self):
    with self.assertRaisesRegex(ValueError, "--use other=spare: the array other is not read or written"):
      run_emulation(USE_FILE, "chain", uses=[("other", "spare")])
    with self.assertRaisesRegex(ValueError, "--use input=nope: the array nope is defined in no file"):
      run_emulation(USE_FILE, "chain", uses=[("input", "nope")])
    with self.assertRaisesRegex(ValueError, "--use input=small: the two arrays must have the same size"):
      run_emulation(USE_FILE, "chain", uses=[("input", "small")])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_the_option_of_the_command_gives_the_arrays_and_refuses_what_is_not_a_pair(self):
    with tempfile.TemporaryDirectory() as folder:
      path = os.path.join(folder, "chain.vmeg.cpp")
      with open(path, "w", encoding="utf-8") as f:
        f.write(USE_FILE)
      out = io.StringIO()
      with contextlib.redirect_stdout(out):
        self.assertEqual(vmeemu_main(["--run", "chain", path, "--use", "input=other", "--buffers-words", "4"]), 0)
      self.assertEqual(out.getvalue().splitlines()[1], "0x00000028, 0x00000050, 0x00000078, 0x000000a0,")
      for arguments in (["--run", "chain", path, "--use", "input"], ["--run", "chain", path, "--use", "input=other", "--use", "input=spare"], ["--list", path, "--use", "input=other"]):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
          vmeemu_main(arguments)


POINTERS = (
  "volatile Buffer one[4] = { 1, 2, 3, 4 };\n"
  "volatile Buffer two[4] = { 10, 20, 30, 40 };\n"
  "volatile Buffer* chosen = two;\n"
  ".kernel doubler direct {\n"
  "  Agu top = { count: 3 }, write = { count: 3, cyc: auto };\n"
  "  .pe0 { .top = top; .write = write; .spad = top0 + top0; }\n"
  "}\n"
  "void meLibOnProcess(void) {\n"
  "  volatile Buffer* local = one;\n"
  "  @emulate \"local\" {\n"
  "    @kernel doubler config {\n      Transfer in = { memory: local, count: 3 };\n      .load { .transfer = in; .scope = local; .offsets { .top0 = 0; } }\n    }\n"
  "    @kernel doubler exec {\n    }\n"
  "  }\n"
  "  @emulate \"global\" {\n"
  "    @kernel doubler config {\n      Transfer in = { memory: chosen, count: 3 };\n      .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n    }\n"
  "    @kernel doubler exec {\n    }\n"
  "  }\n"
  "}\n"
)


NESTED_POINTER = POINTERS.replace(
  "  volatile Buffer* local = one;\n  @emulate \"local\" {\n",
  "  @emulate \"local\" {\n    while (1) {\n      volatile Buffer* local = one;\n",
).replace(
  "    @kernel doubler exec {\n    }\n  }\n  @emulate \"global\" {\n",
  "    @kernel doubler exec {\n    }\n    }\n  }\n  @emulate \"global\" {\n",
)


COMPUTED_POINTER = POINTERS.replace("  volatile Buffer* local = one;\n", "  volatile Buffer* table[2] = { one, two };\n  volatile Buffer* local = table[1];\n")


class PointerTest(unittest.TestCase):
  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_buffer_pointer_initialised_with_an_array_name_reads_that_array_in_the_emulation(self):
    local = run_emulation(POINTERS, "local")
    self.assertEqual([local.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [2, 4, 6, 8])
    chosen = run_emulation(POINTERS, "global")
    self.assertEqual([chosen.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [20, 40, 60, 80])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_pointer_declared_in_a_nested_block_of_the_emulate_block_is_found(self):
    self.assertIn("while (1)", NESTED_POINTER)
    nested = run_emulation(NESTED_POINTER, "local")
    self.assertEqual([nested.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [2, 4, 6, 8])
    self.assertEqual(nested.warnings, [])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_the_option_use_gives_an_array_to_a_pointer_whatever_it_is_initialised_with(self):
    local = run_emulation(COMPUTED_POINTER, "local", uses=[("local", "one")])
    self.assertEqual([local.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [2, 4, 6, 8])
    chosen = run_emulation(POINTERS, "global", uses=[("chosen", "one")])
    self.assertEqual([chosen.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [2, 4, 6, 8])
    with self.assertRaisesRegex(ValueError, "--use chosen=nothing: the array nothing is defined in no file"):
      run_emulation(POINTERS, "global", uses=[("chosen", "nothing")])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_a_pointer_that_nothing_gives_an_array_to_reads_zeros_and_is_reported(self):
    unbound = run_emulation(COMPUTED_POINTER, "local")
    self.assertEqual([unbound.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [0, 0, 0, 0])
    self.assertEqual(unbound.warnings, ["the pointer local is not bound to an array, it reads zeros: give it one with --use local=array"])
    self.assertEqual(run_emulation(COMPUTED_POINTER, "local", uses=[("local", "two")]).warnings, [])


EDRAM = (
  "#define FFT_VALUE_COUNT 16\n"
  "volatile Buffer one[4] = { 1, 2, 3, 4 };\n"
  "volatile Buffer two[4] = { 10, 20, 30, 40 };\n"
  "volatile Buffer* real = (volatile u32*)0x40000000;\n"
  "volatile Buffer* imag = (volatile u32*)(0x40000000 | (FFT_VALUE_COUNT * 4 * 2));\n"
  ".kernel doubler direct {\n"
  "  Agu top = { count: 3 }, write = { count: 3, cyc: auto };\n"
  "  .pe0 { .top = top; .write = write; .spad = top0 + top0; }\n"
  "}\n"
  "void meLibOnProcess(void) {\n"
  "  @emulate \"edram\" {\n"
  "    @kernel doubler config {\n      Transfer in = { memory: one, count: 3 };\n      .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n    }\n"
  "    @kernel doubler exec {\n      Transfer out = { memory: real, count: 3 };\n      .store { .transfer = out; .scope = global; .offsets { .base0 = 0; } }\n    }\n"
  "    @kernel doubler config {\n      Transfer in = { memory: two, count: 3 };\n      .load { .transfer = in; .scope = global; .offsets { .top0 = 0; } }\n    }\n"
  "    @kernel doubler exec {\n      Transfer out = { memory: imag, count: 3 };\n      .store { .transfer = out; .scope = global; .offsets { .base0 = 0; } }\n    }\n"
  "    @kernel doubler config {\n      Transfer back = { memory: LAST, count: 3 };\n      .load { .transfer = back; .scope = global; .offsets { .top0 = 0; } }\n    }\n"
  "    @kernel doubler exec {\n    }\n"
  "  }\n"
  "}\n"
)


class AddressPointerTest(unittest.TestCase):
  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_pointers_initialised_with_constant_addresses_keep_them_and_do_not_share_their_memory(self):
    for last, expected in (("real", [4, 8, 12, 16]), ("imag", [40, 80, 120, 160])):
      emulator = run_emulation(EDRAM.replace("LAST", last), "edram")
      self.assertEqual([emulator.scratchpad.read(BASE_OFFSET + i) for i in range(4)], expected)
      self.assertEqual(emulator.warnings, [])


class RoutingHardwareTest(unittest.TestCase):
  SENTINEL = 0x555555

  def run_configured(self, setup):
    emulator = Emulator()
    for pe in range(4):
      emulator.scratchpad.transfer(TOP_OFFSET + pe * BUFFER_WORDS, [(pe + 1) * 0x1000 + i for i in range(BUFFER_WORDS)])
      emulator.scratchpad.transfer(BASE_OFFSET + pe * BUFFER_WORDS, [self.SENTINEL] * BUFFER_WORDS)
    values = {
      ROUTING_REGISTERS["top"]: 0x44444444,
      ROUTING_REGISTERS["base"]: 0x44444444,
      ROUTING_REGISTERS["write"]: 0x44444444,
    }
    setup(values)
    for register, value in values.items():
      emulator.write(DATAPATH_BASE + register * 4, value)
    emulator.write(0x440ff008, 0x18)
    return [
      [emulator.scratchpad.read(BASE_OFFSET + pe * BUFFER_WORDS + i) for i in range(BUFFER_WORDS)]
      for pe in range(4)
    ]

  def configure_pe_add_cst(self, values, pe, top_offset, count, write_offset, constant):
    values[fu_register(pe, "primary")] = ((2 * pe) << 22) | (0x024 << 12)
    values[FU_OPERAND_REGISTERS["primary"] + 2 * pe + 1] = constant
    values[agu_register(pe, "top", "mode")] = 0x84000000 | (top_offset & 0xffff)
    values[agu_register(pe, "top", "count")] = 0x10000 | count
    values[agu_register(pe, "write", "mode")] = 0x84000000 | (6 << 16) | (write_offset & 0xffff)
    values[agu_register(pe, "write", "count")] = 0x10000 | count

  def test_44404440_keeps_idle_buffers_untouched_across_1500_writes(self):
    def setup(values):
      values[ROUTING_REGISTERS["top"]] = 0x44404440
      values[ROUTING_REGISTERS["write"]] = 0x44404440
      self.configure_pe_add_cst(values, 0, 0, 1499, 0, 10)

    buffers = self.run_configured(setup)
    self.assertEqual(buffers[0][:1500], [0x1000 + i + 10 for i in range(1500)])
    self.assertEqual(buffers[0][1500:], [self.SENTINEL] * (BUFFER_WORDS - 1500))
    for unused in (1, 2, 3):
      self.assertEqual(buffers[unused], [self.SENTINEL] * BUFFER_WORDS)

  def test_4844_leaks_upper_half_and_d8d1d8dd_isolates_1500_and_neg_offset(self):
    def run_pe0_to_spad2(write_icn, write_offset, count):
      def setup(values):
        values[ROUTING_REGISTERS["top"]] = 0x44404440
        values[ROUTING_REGISTERS["write"]] = write_icn
        self.configure_pe_add_cst(values, 0, 0, count, write_offset, 10)
      return self.run_configured(setup)

    leaked = run_pe0_to_spad2(0x4844, 4096, 1499)
    self.assertEqual(leaked[2][:1500], [0x1000 + i + 10 for i in range(1500)])
    self.assertEqual(leaked[2][1500:], [self.SENTINEL] * (BUFFER_WORDS - 1500))
    self.assertEqual(leaked[0][:1024], [self.SENTINEL] * 1024)
    self.assertEqual(leaked[0][1024:1500], [0x1000 + i + 10 for i in range(1024, 1500)])
    self.assertEqual(leaked[0][1500:], [self.SENTINEL] * (BUFFER_WORDS - 1500))
    for passive in (1, 3):
      self.assertEqual(leaked[passive][:1024], [self.SENTINEL] * 1024)
      self.assertEqual(leaked[passive][1024:1500], [0] * 476)
      self.assertEqual(leaked[passive][1500:], [self.SENTINEL] * (BUFFER_WORDS - 1500))

    isolated = run_pe0_to_spad2(0xd8d1d8dd, 4096, 1499)
    self.assertEqual(isolated[2][:1500], [0x1000 + i + 10 for i in range(1500)])
    self.assertEqual(isolated[2][1500:], [self.SENTINEL] * (BUFFER_WORDS - 1500))
    for unused in (0, 1, 3):
      self.assertEqual(isolated[unused], [self.SENTINEL] * BUFFER_WORDS)

    neg_isolated = run_pe0_to_spad2(0xd8d1d8dd, 4092, 11)
    self.assertEqual(neg_isolated[2][:8], [0x1000 + i + 14 for i in range(8)])
    self.assertEqual(neg_isolated[2][8:], [self.SENTINEL] * (BUFFER_WORDS - 8))
    for unused in (0, 1, 3):
      self.assertEqual(neg_isolated[unused], [self.SENTINEL] * BUFFER_WORDS)

  def test_half_gating_write_disable_bit19_and_top_read_clamping(self):
    def run_write_case(write_icn, write_offset=1020):
      def setup(values):
        values[ROUTING_REGISTERS["top"]] = 0x34443444
        values[ROUTING_REGISTERS["write"]] = write_icn
        self.configure_pe_add_cst(values, 3, 1020, 7, write_offset, 5)
      return self.run_configured(setup)

    def assert_upper_only(res, target_bank):
      self.assertEqual(res[target_bank][1020:1024], [self.SENTINEL] * 4)
      self.assertEqual(res[target_bank][1024:1028], [0x4000 + i + 5 for i in range(1024, 1028)])
      for unused in range(4):
        if unused != target_bank:
          self.assertEqual(res[unused], [self.SENTINEL] * BUFFER_WORDS)

    assert_upper_only(run_write_case(0x34447444), 3)
    assert_upper_only(run_write_case(0xccc3cccf), 0)
    self.assertEqual(run_write_case(0xccc3cccb)[0][1020:1028], [0x4000 + i + 5 for i in range(1020, 1028)])

    for dead_icn, off in ((0xcccbcccb, 1020), (0xffffffff, 3 * BUFFER_WORDS + 1020)):
      res_dead = run_write_case(dead_icn, off)
      for buf in range(4):
        self.assertEqual(res_dead[buf], [self.SENTINEL] * BUFFER_WORDS)

    assert_upper_only(run_write_case(0xbcc0fccc, 3 * BUFFER_WORDS + 1020), 3)

    def setup_top_clamping(top_icn):
      def setup(values):
        values[ROUTING_REGISTERS["top"]] = top_icn
        values[ROUTING_REGISTERS["write"]] = 0x44404440
        self.configure_pe_add_cst(values, 0, 1020, 7, 1020, 5)
      return self.run_configured(setup)[0][1020:1028]

    self.assertEqual(setup_top_clamping(0x44404444), [0x13ff + 5] * 4 + [0x1400 + i + 5 for i in range(4)])
    self.assertEqual(setup_top_clamping(0x44444440), [0x1000 + 1020 + i + 5 for i in range(4)] + [0x17ff + 5] * 4)
    self.assertEqual(setup_top_clamping(0x44444444), [0x13ff + 5] * 4 + [0x17ff + 5] * 4)
    self.assertEqual(setup_top_clamping(0x8888888c), [0x13ff + 5] * 4 + [0x1400 + i + 5 for i in range(4)])
    self.assertEqual(setup_top_clamping(0x888c8888), [0x1000 + 1020 + i + 5 for i in range(4)] + [0x17ff + 5] * 4)

  def test_mixed_direct_and_fullrange_write_without_0x4(self):
    def setup(values):
      values[ROUTING_REGISTERS["top"]] = 0x44104410
      values[ROUTING_REGISTERS["write"]] = 0x8e128e1e
      self.configure_pe_add_cst(values, 0, 0, 7, 3 * BUFFER_WORDS, 5)
      self.configure_pe_add_cst(values, 1, 0, 7, 0, 9)

    buffers = self.run_configured(setup)
    self.assertEqual(buffers[1][:8], [0x2000 + i + 9 for i in range(8)])
    self.assertEqual(buffers[3][:8], [0x1000 + i + 5 for i in range(8)])
    for unused in (0, 2):
      self.assertEqual(buffers[unused], [self.SENTINEL] * BUFFER_WORDS)

  def test_fullrange_2048_words_extends_staging_without_overflow(self):
    def setup(values):
      values[ROUTING_REGISTERS["top"]] = 0x55505550
      values[ROUTING_REGISTERS["write"]] = 0xd8d1d8dd
      self.configure_pe_add_cst(values, 0, 0, BUFFER_WORDS - 1, 2 * BUFFER_WORDS, 10)

    buffers = self.run_configured(setup)
    self.assertEqual(buffers[2], [0x1000 + i + 10 for i in range(BUFFER_WORDS)])
    for unused in (0, 1, 3):
      self.assertEqual(buffers[unused], [self.SENTINEL] * BUFFER_WORDS)


PRELOAD = (
  "      Transfer t0 = { memory: src0, count: 7 }, t2 = { memory: src2, count: 7 }, p = { memory: fill, count: 3 };\n"
  "      .load { .transfer = t0; .scope = global; .offsets { .top0 = 0; } }\n"
  "      .load { .transfer = t2; .scope = global; .offsets { .top2 = 0; .top3 = 0; } }\n"
  "      .load { .transfer = p; .scope = global; .offsets { .base0 = 0; .base1 = 0; .base2 = 0; .base3 = 0; } }\n"
)

CROSSBAR_PROGRAM = (
  "volatile Buffer src0[8] = { 10, 20, 30, 40, 50, 60, 70, 80 };\n"
  "volatile Buffer src2[8] = { 100, 200, 300, 400, 500, 600, 700, 800 };\n"
  "volatile Buffer fill[4] = { 99, 99, 99, 99 };\n"
  ".kernel k_redirect direct {\n"
  "  .pe0 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad[2] = top0 + 1; }\n"
  "}\n"
  ".kernel k_swap direct {\n"
  "  .pe0 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad[3] = top0 + 1; }\n"
  "  .pe3 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad[0] = top3 + 2; }\n"
  "}\n"
  ".kernel k_double direct {\n"
  "  .regs { .icn { .write = 0xaa80aa88; } }\n"
  "  .pe0 { .top = { count: 7 }; .write = { count: 7, cyc: auto, offset: 2044 }; .spad = top0 + 1; }\n"
  "  .pe2 { .top = { count: 7 }; .write = { count: 7, cyc: auto, offset: 6140 }; .spad = top2 + 2; }\n"
  "}\n"
  ".kernel k_align direct {\n"
  "  .pe0 { .top = { count: 3 }; .write = { count: 3, cyc: auto, offset: 4 }; .spad[2] = top0 + 1; }\n"
  "}\n"
  ".kernel k_neg direct {\n"
  "  .pe0 { .top = { count: 7 }; .write = { count: 7, cyc: auto, offset: -4 }; .spad[2] = top0 + 3; }\n"
  "}\n"
  "void meLibOnProcess(void) {\n"
  f"  @emulate \"redirect\" {{\n    @kernel k_redirect config {{\n{PRELOAD}    }}\n    @kernel k_redirect exec {{ }}\n  }}\n"
  f"  @emulate \"swap\" {{\n    @kernel k_swap config {{\n{PRELOAD}    }}\n    @kernel k_swap exec {{ }}\n  }}\n"
  f"  @emulate \"double\" {{\n    @kernel k_double config {{\n{PRELOAD}    }}\n    @kernel k_double exec {{ }}\n  }}\n"
  f"  @emulate \"align\" {{\n    @kernel k_align config {{\n{PRELOAD}    }}\n    @kernel k_align exec {{ }}\n  }}\n"
  f"  @emulate \"neg\" {{\n    @kernel k_neg config {{\n{PRELOAD}    }}\n    @kernel k_neg exec {{ }}\n  }}\n"
  "}\n"
)


class CrossbarRedirectTest(unittest.TestCase):
  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_redirected_spad_writes_only_target_buffer(self):
    redirect = run_emulation(CROSSBAR_PROGRAM, "redirect")
    self.assertEqual([redirect.scratchpad.read(BASE_OFFSET + 2 * BUFFER_WORDS + i) for i in range(4)], [11, 21, 31, 41])
    for buf in (0, 1, 3):
      self.assertEqual([redirect.scratchpad.read(BASE_OFFSET + buf * BUFFER_WORDS + i) for i in range(4)], [99, 99, 99, 99])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_swapped_crossbar_outputs(self):
    swap = run_emulation(CROSSBAR_PROGRAM, "swap")
    self.assertEqual([swap.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [102, 202, 302, 402])
    self.assertEqual([swap.scratchpad.read(BASE_OFFSET + 3 * BUFFER_WORDS + i) for i in range(4)], [11, 21, 31, 41])
    for buf in (1, 2):
      self.assertEqual([swap.scratchpad.read(BASE_OFFSET + buf * BUFFER_WORDS + i) for i in range(4)], [99, 99, 99, 99])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_double_buffer_linear_boundary_crossing(self):
    dbl = run_emulation(CROSSBAR_PROGRAM, "double")
    self.assertEqual([dbl.scratchpad.read(BASE_OFFSET + 2044 + i) for i in range(8)], [11, 21, 31, 41, 51, 61, 71, 81])
    self.assertEqual([dbl.scratchpad.read(BASE_OFFSET + 6140 + i) for i in range(8)], [102, 202, 302, 402, 502, 602, 702, 802])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_redirected_spad_positive_offset_alignment(self):
    align = run_emulation(CROSSBAR_PROGRAM, "align")
    self.assertEqual([align.scratchpad.read(BASE_OFFSET + 2 * BUFFER_WORDS + 4 + i) for i in range(4)], [11, 21, 31, 41])
    for buf in range(4):
      self.assertEqual([align.scratchpad.read(BASE_OFFSET + buf * BUFFER_WORDS + i) for i in range(4)], [99, 99, 99, 99])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_redirected_spad_negative_offset_alignment(self):
    neg = run_emulation(CROSSBAR_PROGRAM, "neg")
    self.assertEqual([neg.scratchpad.read(BASE_OFFSET + 2 * BUFFER_WORDS + i) for i in range(4)], [53, 63, 73, 83])
    self.assertEqual([neg.scratchpad.read(BASE_OFFSET + 2 * BUFFER_WORDS - 4 + i) for i in range(4)], [0, 0, 0, 0])
    for buf in (0, 1, 3):
      self.assertEqual([neg.scratchpad.read(BASE_OFFSET + buf * BUFFER_WORDS + i) for i in range(4)], [99, 99, 99, 99])


class WriteRoutingAndErrorTest(unittest.TestCase):
  def run_write_case(self, write_routing=0x44404440, mode=0x84060000, count=7, format0=0, format1=0):
    emulator = Emulator()
    registers = emulator.registers
    registers[:] = [0] * 106
    registers[ROUTING_REGISTERS["top"]] = 0x44404440
    registers[ROUTING_REGISTERS["base"]] = 0x44444444
    registers[ROUTING_REGISTERS["write"]] = write_routing
    registers[fu_register(0, "primary")] = (0 << 27) | (0x024 << 12)
    registers[agu_register(0, "top", "mode")] = 0x84000000
    registers[agu_register(0, "top", "count")] = 0x10000 | 7
    registers[agu_register(0, "write", "mode")] = mode
    registers[agu_register(0, "write", "count")] = 0x10000 | count
    registers[agu_register(0, "write", "format0")] = format0
    registers[agu_register(0, "write", "format1")] = format1
    emulator.scratchpad.transfer(TOP_OFFSET, [1, 2, 3, 4, 5, 6, 7, 8])
    emulator.trigger()
    return emulator

  def test_write_routing_direct_wraps_while_extended_ignores_foreign_banks(self):
    direct = self.run_write_case(0x44404440, 0x84060000 | 2044)
    self.assertEqual([direct.scratchpad.read(BASE_OFFSET + 2044 + i) for i in range(4)], [1, 2, 3, 4])
    self.assertEqual([direct.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [5, 6, 7, 8])
    self.assertEqual([direct.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + i) for i in range(4)], [0, 0, 0, 0])
    extended = self.run_write_case(0x44404448, 0x84060000 | 2044)
    self.assertEqual([extended.scratchpad.read(BASE_OFFSET + 2044 + i) for i in range(4)], [1, 2, 3, 4])
    self.assertEqual([extended.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [0, 0, 0, 0])
    self.assertEqual([extended.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + i) for i in range(4)], [0, 0, 0, 0])

  def test_write_agu_errors_reject_invalid_sync_format_and_mode(self):
    with self.assertRaisesRegex(ValueError, "needs 6 - cyc \\+ bubbles of at least 7"):
      self.run_write_case(mode=0x84020000, format1=0x200000)
    with self.assertRaisesRegex(ValueError, "write AGU of pe0 are not modeled"):
      self.run_write_case(format0=0x1000)
    mode0 = self.run_write_case(mode=0x80000000)
    self.assertEqual([mode0.scratchpad.read(BASE_OFFSET + i) for i in range(4)], [2, 0, 0, 0])


EXTENDED_PROGRAM = (
  "volatile Buffer src0[4] = { 10, 20, 30, 40 };\n"
  "volatile Buffer srcb[4] = { 1, 2, 3, 4 };\n"
  "volatile Buffer hi4[4] = { 100, 200, 300, 400 };\n"
  "volatile Buffer keep[4] = { 77, 77, 77, 77 };\n"
  ".kernel k_ext extended {\n"
  "  Transfer t0 = { memory: src0, count: 3 }, tb = { memory: srcb, count: 3 }, th = { memory: hi4, count: 3 }, tk = { memory: keep, count: 3 };\n"
  "  .load { .transfer = t0; .scope = global; .offsets { .top0 = 0; .top1 = 0; } }\n"
  "  .load { .transfer = tb; .scope = global; .offsets { .base0 = 0; } }\n"
  "  .load { .transfer = th; .scope = global; .offsets { .top4 = 0; } }\n"
  "  .load { .transfer = tk; .scope = global; .offsets { .base4 = 0; .base5 = 0; } }\n"
  "  Staging tmp, s;\n"
  "  .pe0 { .top = { count: 3 }; .base = { count: 3 }; tmp = top0 + base0; s = tmp + 1; }\n"
  "  .pe1 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad = top1 + 5; }\n"
  "  .pe4 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad = top4 + s; }\n"
  "}\n"
  ".kernel k_single extended {\n"
  "  Transfer th = { memory: hi4, count: 3 }, tk = { memory: keep, count: 3 };\n"
  "  .load { .transfer = th; .scope = global; .offsets { .top5 = 0; } }\n"
  "  .load { .transfer = tk; .scope = global; .offsets { .base1 = 0; } }\n"
  "  .pe5 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad = top5 + 9; }\n"
  "}\n"
  "void meLibOnProcess(void) {\n"
  "  @emulate \"ext\" {\n    @kernel k_ext config | exec { }\n  }\n"
  "  @emulate \"single\" {\n    @kernel k_single config | exec { }\n  }\n"
  "}\n"
)


class ExtendedKernelE2ETest(unittest.TestCase):
  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_two_pass_extended_chains_cross_staging_and_zeroes_pass1(self):
    ext = run_emulation(EXTENDED_PROGRAM, "ext")
    self.assertEqual([ext.scratchpad.read(BASE_OFFSET + 1024 + i) for i in range(4)], [112, 223, 334, 445])
    self.assertEqual([ext.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + i) for i in range(4)], [15, 25, 35, 45])
    self.assertEqual([ext.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + 1024 + i) for i in range(4)], [77, 77, 77, 77])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_single_pass_extended_runs_pass2_without_touching_low_half(self):
    single = run_emulation(EXTENDED_PROGRAM, "single")
    self.assertEqual([single.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + 1024 + i) for i in range(4)], [109, 209, 309, 409])
    self.assertEqual([single.scratchpad.read(BASE_OFFSET + BUFFER_WORDS + i) for i in range(4)], [77, 77, 77, 77])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_loop07_with_staging_writes_all_eight_halves(self):
    buffers = "".join(f"volatile Buffer in{i}[4] = {{ {10 * i}, {10 * i + 1}, {10 * i + 2}, {10 * i + 3} }};\n" for i in range(8))
    program = (
      buffers
      + "@emulate \"loop07\"\n.kernel loop07 extended {\n"
      + loads(*( ("global", f"top{i}", 4, 0, f"in{i}") for i in range(8) ))
      + "  Staging s[8];\n  for i in 0..7 {\n    pe[i] {\n      .top = { count: 3 };\n      .write = { count: 3, cyc: auto };\n      s[i] = top[i] + (i + 1);\n      .spad = s[i] + 10;\n    }\n  }\n}\n"
    )
    emu = run_emulation(program, "loop07")
    for i in range(8):
      half = 1024 if i >= 4 else 0
      self.assertEqual([emu.scratchpad.read(BASE_OFFSET + (i & 3) * BUFFER_WORDS + half + k) for k in range(4)], [10 * i + k + i + 11 for k in range(4)])


class PipelineE2ETest(unittest.TestCase):
  def run_pipe(self, body, extra_bufs="", extra_loads=""):
    src = (
      f"volatile Buffer a[8] = {{ 10, 11, 12, 13, 14, 15, 16, 17 }}, out[8];\n{extra_bufs}@emulate \"p\"\n.kernel p pipeline {{\n"
      f"  Transfer ta = {{ memory: a, count: 7 }}, tout = {{ memory: out, count: 7 }};\n"
      f"  .load {{ .transfer = ta; .scope = global; .offsets {{ .top0 = 0; }} }}\n{extra_loads}"
      f"  .flow {{\n    .count = 7;\n{body}\n  }}\n  .store {{ .transfer = tout; .scope = global; }}\n}}\n@kernel p config | exec\nvoid run(void) {{ }}\n"
    )
    emu = run_emulation(src, "p")
    return emu, emu.get_memory(emu.dmac[DMAC_MEMORY_ADDRESS], 8)

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_slot_dag_logic_shift_and_two_pass_emulate(self):
    extra = "volatile Buffer b[8] = { 2, 4, 6, 8, 10, 12, 14, 16 };\n"
    loads_b = "  Transfer tb = { memory: b, count: 7 };\n  .load { .transfer = tb; .scope = global; .offsets { .base0 = 0; } }\n"
    body = "    Slot tap = (base0 & 0xff) >> 1;\n    .slot = top0 + tap;\n" + "".join("    .slot = slot + 1;\n" for _ in range(7)) + "    .slot = slot + tap;"
    emu, got = self.run_pipe(body, extra, loads_b)
    self.assertEqual(got, [10 + k + (k + 1) + 7 + (k + 1) for k in range(8)])
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + k) for k in range(8)], [2 * (k + 1) for k in range(8)])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_four_pass_pingpong_2x2_and_store_emulate(self):
    _, got = self.run_pipe("    .slot = top0 + 1;\n" + "".join("    .slot = slot + 1;\n" for _ in range(24)))
    self.assertEqual(got, [10 + k + 25 for k in range(8)])


class ReadAguCycE2ETest(unittest.TestCase):
  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_read_cyc_auto_offsets_mode2_and_last_reads_hold(self):
    src = (
      "volatile Buffer a[8] = { 10, 11, 12, 13, 14, 15, 16, 17 };\n"
      "volatile Buffer b[8] = { 100, 101, 102, 103, 104, 105, 106, 107 };\n"
      "volatile Buffer out1[8], out2[8];\n"
      ".kernel k1 direct {\n"
      "  Transfer ta = { memory: a, count: 7 }, tb = { memory: b, count: 7 }, to = { memory: out1, count: 7 };\n"
      "  .load { .transfer = ta; .scope = global; .offsets { .top0 = 0; .top2 = 0; } }\n"
      "  .load { .transfer = tb; .scope = global; .offsets { .base1 = 0; } }\n"
      "  Staging s0, s1;\n"
      "  Agu(2) r = { count: 7, offset: 2, inner0: { count: 1, step: 1 }, repeat: true, cyc: 3 };\n"
      "  .pe0 { .top = { count: 7 }; s0 = top0 + 1; }\n"
      "  .pe1 { .base = r; s1 = s0 + base1; }\n"
      "  .pe2 { .top = { count: 7, offset: -2, cyc: auto }; .write = { count: 7, cyc: auto }; .spad = s1 + top2; }\n"
      "  .store { .transfer = to; .scope = global; .offsets { .base2 = 0; } }\n"
      "}\n"
      ".kernel k2 direct {\n"
      "  Transfer ta = { memory: a, count: 7 }, to = { memory: out2, count: 7 };\n"
      "  .load { .transfer = ta; .scope = global; .offsets { .top2 = 0; } }\n"
      "  .pe2 { .top = { count: 7, offset: 1, cyc: 3 }; .write = { count: 7, cyc: auto }; .spad = top2 + 0; }\n"
      "  .store { .transfer = to; .scope = global; .offsets { .base2 = 0; } }\n"
      "}\n"
      "void run(void) {\n"
      "  @emulate \"read_cyc\" {\n"
      "    @kernel k1 config | exec { }\n"
      "    @kernel k2 config | exec { }\n"
      "  }\n"
      "}\n"
    )
    emu = run_emulation(src, "read_cyc")
    base_ring = [102, 103, 102, 103, 102, 103, 102, 103]
    top2_neg = [0, 0, 10, 11, 12, 13, 14, 15]
    self.assertEqual([emu.scratchpad.read(BASE_OFFSET + 2 * BUFFER_WORDS + k) for k in range(8)], [15, 15, 15, 11, 12, 13, 14, 15])
    self.assertEqual(emu.get_memory(emu.dmac[DMAC_MEMORY_ADDRESS] - 64, 8), [(10 + k + 1) + base_ring[k] + top2_neg[k] for k in range(8)])


class HalvesTransferTest(unittest.TestCase):
  def run_xfer(self, mem, ctrl, addr, dims, step=0, gsize=0, gsteps=0, init_spad=None):
    emu = Emulator()
    emu.memory.update(mem)
    for k, v in (init_spad or {}).items():
      emu.scratchpad.write(k, v)
    for reg, val in ((DMAC_MEMORY_ADDRESS, addr), (DMAC_SCRATCHPAD_OFFSET, 0), (DMAC_COUNT, dims), (DMAC_ITERATION_STEP, step), (DMAC_GROUP_SIZE, gsize), (DMAC_GROUP_STEPS, gsteps), (DMAC_CONTROL, ctrl)):
      emu.write(DMAC_BASE + reg * 4, val)
    return emu

  def test_mem_to_16_and_mem_from_16_sign_step_gap_group_and_non_clobber(self):
    e = self.run_xfer({0x100: 0x556A8001, 0x104: 0x996A8001}, MEM_TO_16, 0x100, 3)
    self.assertEqual([e.scratchpad.read(i) for i in range(4)], [0xffff8001, 0x556a, 0xffff8001, 0xffff996a])
    e = self.run_xfer({0x100: 0xABCD1234, 0x104: 0xFEDCBA98}, MEM_TO_16, 0x100, (1 << 16) | 1, step=0)
    self.assertEqual([e.scratchpad.read(i) for i in range(4)], [0x1234, 0xffffabcd, 0x1234, 0xffffabcd])
    e = self.run_xfer({0x100: 0xABCD1234, 0x104: 0xFEDCBA98}, MEM_TO_16, 0x100, 1 << 16, step=4)
    self.assertEqual([e.scratchpad.read(i) for i in range(2)], [0x1234, 0xffffba98])
    e = self.run_xfer({0x100: 0xABCD1234, 0x104: 0xFEDCBA98}, MEM_TO_16, 0x100, 3, gsize=1, gsteps=(4 << 16) | 1)
    self.assertEqual([e.scratchpad.read(i) for i in (0, 1, 4, 5)], [0x1234, 0xffffabcd, 0xffffba98, 0xfffffedc])
    e = self.run_xfer({0x100: 0x55555555, 0x104: 0x55555555}, MEM_FROM_16, 0x100, 1 << 16, step=4, init_spad={0: 0x1, 1: 0xff8003})
    self.assertEqual([e.memory[0x100], e.memory[0x104]], [0x55550001, 0x55558003])
    for kw, msg in (({"dims": 1, "step": 1}, "16-bit iteration step 1"), ({"addr": 0x101, "dims": 0}, "aligned on 2 bytes")):
      with self.assertRaisesRegex(ValueError, msg):
        self.run_xfer({0x100: 0}, MEM_TO_16, **({"addr": 0x100} | kw))

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_transfer_halves_emulate_roundtrip(self):
    src = (
      "volatile Buffer in[2] = { 0x0005fffe, 0xfffa000a }, out[2];\n@emulate \"h\"\n.kernel k direct {\n"
      "  Transfer(Halves) ti = { memory: in, count: 0, gap: 3 }, to = { memory: out, count: 0, gap: 3 };\n"
      "  .load { .transfer = ti; .scope = global; .offsets { .top0 = 0; } }\n  .pe0 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad = top0 + 3; }\n"
      "  .store { .transfer = to; .scope = global; .offsets { .base0 = 0; } }\n}\n@kernel k config | exec\nvoid run(void) { }\n"
    )
    emu = run_emulation(src, "h")
    self.assertEqual(emu.get_memory(emu.dmac[DMAC_MEMORY_ADDRESS], 2), [0x00080001, 0xfffd000d])

  def test_mem_to_8_and_mem_from_8_sign_step_unaligned_basic_and_non_clobber(self):
    e = self.run_xfer({0x100: 0x807f0100, 0x104: 0xab12ff81}, MEM_TO_8, 0x100, 7)
    self.assertEqual([e.scratchpad.read(i) for i in range(8)], [0, 1, 0x7f, 0xffffff80, 0xffffff81, 0xffffffff, 0x12, 0xffffffab])
    e = self.run_xfer({0x100: 0x807f0100, 0x104: 0xab12ff81}, MEM_TO_8, 0x101, 3 << 16, step=2)
    self.assertEqual([e.scratchpad.read(i) for i in range(4)], [1, 0xffffff80, 0xffffffff, 0xffffffab])
    e = self.run_xfer({0x100: 0x807f0100}, BASIC_TO_8, 0x100, 3)
    self.assertEqual([e.scratchpad.read(i) for i in range(4)], [0, 1, 0x7f, 0xffffff80])
    e = self.run_xfer({0x100: 0x55555555, 0x104: 0x55555555}, MEM_FROM_8, 0x101, 1 << 16, step=4, init_spad={0: 0x11, 1: 0xffff83})
    self.assertEqual([e.memory[0x100], e.memory[0x104]], [0x55551155, 0x55558355])
    e = self.run_xfer({0x100: 0x55555555}, BASIC_FROM_8, 0x100, 3, init_spad={0: 0x11, 1: 0x22, 2: 0x83, 3: 0xff})
    self.assertEqual(e.memory[0x100], 0xff832211)

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_transfer_bytes_emulate_roundtrip(self):
    src = (
      "volatile Buffer in[1] = { 0xfe05ff01 }, out[1];\n@emulate \"b\"\n.kernel k direct {\n"
      "  Transfer(Bytes) ti = { memory: in, count: 0, gap: 3 }, to = { memory: out, count: 0, gap: 3 };\n"
      "  .load { .transfer = ti; .scope = global; .offsets { .top0 = 0; } }\n  .pe0 { .top = { count: 3 }; .write = { count: 3, cyc: auto }; .spad = top0 + 3; }\n"
      "  .store { .transfer = to; .scope = global; .offsets { .base0 = 0; } }\n}\n@kernel k config | exec\nvoid run(void) { }\n"
    )
    emu = run_emulation(src, "b")
    self.assertEqual(emu.get_memory(emu.dmac[DMAC_MEMORY_ADDRESS], 1), [0x01080204])

  def test_agu_top_step_wraps_11bit_modulo_2048(self):
    def run_step(step_val, high_half=0):
      emu = Emulator()
      for i in range(16):
        emu.scratchpad.write(TOP_OFFSET + i, 0x100 + i)
        if high_half:
          emu.scratchpad.write(TOP_OFFSET + 1024 + i, high_half + i)
      emu.write(DATAPATH_BASE + 28 * 4, 0x44404440)
      emu.write(DATAPATH_BASE + 29 * 4, 0x44444444)
      emu.write(DATAPATH_BASE + 30 * 4, 0x44404440)
      emu.write(DATAPATH_BASE + 27 * 4, 0)
      emu.write(DATAPATH_BASE + agu_register(0, "top", "mode") * 4, 0x84000000)
      emu.write(DATAPATH_BASE + agu_register(0, "top", "count") * 4, (step_val << 16) | 15)
      emu.write(DATAPATH_BASE + agu_register(0, "write", "mode") * 4, 0x84060000)
      emu.write(DATAPATH_BASE + agu_register(0, "write", "count") * 4, (1 << 16) | 15)
      emu.write(DATAPATH_BASE + fu_register(0, "primary") * 4, (0 << 27) | (0 << 22) | (0x004 << 12))
      emu.write(DMAC_BASE + DMAC_CONTROL * 4, 0x18)
      return [emu.scratchpad.read(BASE_OFFSET + i) for i in range(16)]
    self.assertEqual(run_step(0x0401), [0x100, 0, 0x102, 0, 0x104, 0, 0x106, 0, 0x108, 0, 0x10a, 0, 0x10c, 0, 0x10e, 0])
    self.assertEqual(run_step(0x0401, 0x200), [0x100, 0x201, 0x102, 0x203, 0x104, 0x205, 0x106, 0x207, 0x108, 0x209, 0x10a, 0x20b, 0x10c, 0x20d, 0x10e, 0x20f])
    self.assertEqual(run_step(0x0601), [0x100, 0, 0, 0, 0x104, 0, 0, 0, 0x108, 0, 0, 0, 0x10c, 0, 0, 0])
    self.assertEqual(run_step(0x0101), [0x100, 0, 0, 0, 0, 0, 0, 0, 0x108, 0, 0, 0, 0, 0, 0, 0])
    self.assertEqual(run_step(0x0801), [0x100 + i for i in range(16)])

  @unittest.skipUnless(shutil.which("g++"), "g++ is needed to build the host program")
  def test_emulate_block_with_clear_action(self):
    src = (
      "volatile Buffer in[4] = { 10, 20, 30, 40 }, out[4];\n.kernel k pipeline {\n"
      "  Transfer ti = { memory: in, count: 3 }, to = { memory: out, count: 3 };\n"
      "  .load { .transfer = ti; .scope = global; .offsets { .top0 = 0; } }\n"
      "  .flow { .count = 3; .slot = top0 + 5; }\n  .store { .transfer = to; .scope = global; }\n}\n"
      "void run(void) { @emulate \"c\" { @kernel k config | exec | clear {} } }\n"
    )
    emu = run_emulation(src, "c", compat="fat")
    self.assertEqual(emu.get_memory(emu.dmac[DMAC_MEMORY_ADDRESS], 4), [15, 25, 35, 45])

  def test_emulations_and_host_program_propagate_compat_fat(self):
    import vmee.listing
    from unittest import mock

    src = (
      "volatile Buffer in[4] = { 1, 2, 3, 4 }, out[4];\n.kernel k pipeline {\n"
      "  Transfer ti = { memory: in, count: 3 }, to = { memory: out, count: 3 };\n"
      "  .load { .transfer = ti; .scope = global; .offsets { .top0 = 0; } }\n"
      "  .flow { .count = 3; .slot = top0 + 1; }\n  .store { .transfer = to; .scope = global; }\n}\n"
      "void run(void) { @emulate \"f\" { @kernel k config | exec {} } }\n"
    )
    emulations.cache_clear()
    with mock.patch.object(vmee.listing, "kernel_transfers", wraps=vmee.listing.kernel_transfers) as mocked:
      emulations(src, "f", compat="fat")
      emulations.cache_clear()
      host_program(src, "f", compat="fat")
      self.assertGreaterEqual(mocked.call_count, 2)
      for call in mocked.call_args_list:
        compat = call.kwargs.get("compat", call.args[5] if len(call.args) > 5 else None)
        self.assertEqual(compat, "fat")


if __name__ == "__main__":
  unittest.main()
