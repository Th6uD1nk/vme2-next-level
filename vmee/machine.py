from vmee.agu import run_length, stream_at, stream_offsets, write_offsets, write_routes
from vmee.dmac import BASIC_FROM_8, BASIC_TO_8, CLEAR_LOCAL_BUFFER, CONTEXT_TRANSFER_BITS, CONTEXT_TRANSFER_MASK, DMAC_BASE, DMAC_CONTROL, DMAC_COUNT, DMAC_GROUP_SIZE, DMAC_GROUP_STEPS, DMAC_ITERATION_STEP, DMAC_MEMORY_ADDRESS, DMAC_REGISTER_COUNT, DMAC_SCRATCHPAD_OFFSET, ITERATE_TO_MEMORY, ITERATE_TO_SCRATCHPAD, ITERATION_STEP_BYTES, ITERATION_STEP_HALVES, MEM_FROM_16, MEM_FROM_8, MEM_TO_16, MEM_TO_8, PRELOAD_CONTEXT, RING_TO_MEMORY, RING_TO_SCRATCHPAD, TRIGGER
from vmee.fu import execute, fu_operands, opcode_entry
from vmee.memory import BASE_OFFSET, BUFFER_WORDS, EDRAM_BYTES, PHYSICAL_MASK, SCRATCHPAD_BASE, STAGING_COUNT, STAGING_LAG, STAGING_WORDS, Scratchpad
from vmee.registers import CONTEXT_WORDS, DATAPATH_BASE, FU_KINDS, REGISTER_COUNT, SWEN_REGISTER, XPCR_REGISTER, decode_fu, decode_xpcr, fu_register, modifiers_view, output_fu


class Emulator:
  def __init__(self):
    self.scratchpad = Scratchpad()
    self.registers = [0] * REGISTER_COUNT
    self.dmac = [0] * DMAC_REGISTER_COUNT
    self.active = [0] * REGISTER_COUNT
    self.memory = {}
    self.staging = [[0] * STAGING_WORDS for _ in range(STAGING_COUNT)]
    self.modifier_hold = [0, 0]
    self.cycles = 0
    self.last_reads = {}
    self.warnings = []

  def locate(self, address):
    for first, count, registers in ((DATAPATH_BASE, REGISTER_COUNT, self.registers), (DMAC_BASE, DMAC_REGISTER_COUNT, self.dmac)):
      if first <= address < first + 4 * count:
        if address & 3:
          raise ValueError(f"register address {address:#x} is not aligned on 4 bytes")
        return registers, (address - first) >> 2
    if SCRATCHPAD_BASE <= address < DATAPATH_BASE:
      return None
    raise ValueError(f"address {address:#x} is not mapped")

  def read(self, address):
    located = self.locate(address)
    if located is None:
      return self.scratchpad.read_address(address)
    registers, index = located
    return registers[index]

  def write(self, address, value):
    located = self.locate(address)
    if located is None:
      self.scratchpad.write_address(address, value)
    else:
      registers, index = located
      value &= 0xffffffff
      if registers is self.dmac and index == DMAC_CONTROL:
        self.run_control(value)
      registers[index] = value

  def run_control(self, value):
    if value & CONTEXT_TRANSFER_MASK == CONTEXT_TRANSFER_BITS or value == PRELOAD_CONTEXT:
      self.load_context(self.get_memory(self.dmac[DMAC_MEMORY_ADDRESS], CONTEXT_WORDS))
    elif value == CLEAR_LOCAL_BUFFER:
      self.clear_local_buffer()
    elif value == RING_TO_SCRATCHPAD:
      self.ring_to_scratchpad()
    elif value == RING_TO_MEMORY:
      self.ring_to_memory()
    elif value == MEM_TO_16:
      self.mem_to_16()
    elif value == MEM_FROM_16:
      self.mem_from_16()
    elif value in (MEM_TO_8, BASIC_TO_8):
      self.mem_to_8(value == BASIC_TO_8)
    elif value in (MEM_FROM_8, BASIC_FROM_8):
      self.mem_from_8(value == BASIC_FROM_8)
    elif value == ITERATE_TO_SCRATCHPAD:
      self.iterate_to_scratchpad()
    elif value == ITERATE_TO_MEMORY:
      self.iterate_to_memory()
    elif value == TRIGGER:
      self.trigger()

  def transfer_count(self):
    count = self.dmac[DMAC_COUNT]
    if count >> 16:
      raise ValueError(f"the count register {count:#x} has bits above the 16 low bits, not modeled")
    return count + 1

  def staging_slot(self, index, slot):
    if not 0 <= index < STAGING_COUNT:
      raise ValueError(f"STAGING_{index}: staging out of range (STAGING_0 to STAGING_{STAGING_COUNT - 1})")
    if not 0 <= slot < len(self.staging[index]):
      raise ValueError(f"STAGING_{index}: slot {slot} out of range (0 to {len(self.staging[index]) - 1})")
    return self.staging[index]

  def staging_read(self, index, slot):
    value = self.staging_slot(index, slot)[slot]
    return value - 0x1000000 if value & 0x800000 else value

  def staging_write(self, index, slot, value):
    self.staging_slot(index, slot)[slot] = value & 0xffffff

  def simulate_fus(self, cache):
    needed = {}
    pending = []
    for _, _, view in write_routes(self.active):
      source_pe = view["source_pe"]
      pending.append((output_fu(self.active[SWEN_REGISTER], source_pe), source_pe))
    while pending:
      key = pending.pop()
      if key in needed:
        continue
      kind, pe = key
      fu = decode_fu(self.active[fu_register(pe, kind)])
      _, uses = opcode_entry(fu)
      a, b = fu_operands(self.active, pe, kind)
      needed[key] = (fu, uses, a, b, {})
      for side in uses:
        name, _, number = fu[side].partition("_")
        if name == "STAGING" and number.isdigit() and int(number) < STAGING_COUNT:
          pending.append(("primary", int(number)) if int(number) < 4 else ("secondary", int(number) - 4))

    synced = self.synced_reader(self.synced_words())

    def operand(source, cycle):
      name, _, number = source.partition("_")
      if name == "STAGING" and number.isdigit() and int(number) < STAGING_COUNT:
        return self.staging_read(int(number), cycle)
      if name in ("TOP", "BASE") and number.isdigit():
        return stream_at(self, name.lower(), int(number), cycle, cache, synced)
      raise ValueError(f"the operand source {source} is not modeled")

    for cycle in range(self.cycles):
      for (kind, pe), (fu, uses, a, b, state) in needed.items():
        back = operand(fu["back"], cycle) if "back" in uses else 0
        front = operand(fu["front"], cycle) if "front" in uses else 0
        slot = cycle + STAGING_LAG
        if slot >= len(self.staging[0]):
          raise ValueError(f"the run is longer than the staging, the slot {slot} does not exist")
        staging = pe + FU_KINDS[kind]
        previous = self.staging_read(staging, slot - 1) if cycle else None
        self.staging_write(staging, slot, execute(fu, back, front, a, b, previous, state))
    if self.cycles:
      for key in list(cache):
        self.last_reads[key] = stream_at(self, key[0], key[1], self.cycles - 1, cache, synced)

  def active_writes(self):
    items = []
    for bank, driver, view in write_routes(self.active):
      staging = view["source_pe"] + FU_KINDS[output_fu(self.active[SWEN_REGISTER], view["source_pe"])]
      items.append((staging, view, write_offsets(bank, driver, view)))
    return items

  def clamp_modifier(self, value, width, is_unsigned):
    if width <= 0:
      return value
    hi = (1 << (width - 1)) - 1
    lo = 0 if is_unsigned else -(1 << (width - 1))
    return lo if value < lo else hi if value > hi else value

  def apply_modifier_unit(self, unit, even_val, odd_val, hold_idx, is_even):
    if unit["bypass"]:
      val = even_val if is_even else odd_val
    elif is_even:
      val = even_val - odd_val if unit["sub_even"] else even_val + odd_val
    else:
      val = even_val - odd_val if unit["sub_odd"] else even_val + odd_val
    if unit["pre_bias"]:
      val += unit["pre_bias"]
    if unit["add_one"]:
      val += 1
    if unit["post_shift"]:
      val >>= 1
    if unit["hold"]:
      prev = self.modifier_hold[hold_idx]
      self.modifier_hold[hold_idx] = val
      val = val + prev
    return self.clamp_modifier(val, unit["clamp_width"], unit["clamp_unsigned"])

  def pack_writes_xpcr(self, writes, routes):
    xpcr = decode_xpcr(self.active[XPCR_REGISTER])
    if not any(xpcr["write_pack"]):
      return writes
    grouped = {}
    for (_, view, offsets) in routes:
      pe = view["source_pe"]
      if xpcr["write_pack"][pe]:
        grouped.setdefault(pe, [addr for _, addr in offsets])
    if not grouped:
      return writes
    per_pe = {pe: [] for pe in grouped}
    addr_owner = {addr: pe for pe, addrs in grouped.items() for addr in addrs}
    out = []
    for addr, val in writes:
      pe = addr_owner.get(addr)
      if pe is None:
        out.append((addr, val))
      else:
        per_pe[pe].append(val)
    for pe, vals in per_pe.items():
      addrs = grouped[pe]
      for k in range(len(vals) // 2):
        packed = ((vals[2 * k + 1] & 0xff) << 8) | (vals[2 * k] & 0xff)
        out.append((addrs[k], packed))
    return out

  def collect_writes(self):
    mods = modifiers_view(self.active)
    routes = self.active_writes()
    if not mods["active"]:
      writes = []
      for staging, view, offsets in routes:
        for j, address in offsets:
          slot = view["cyc"] + j - view["bubbles"] - STAGING_LAG
          writes.append((address, self.staging_read(staging, slot) if j >= view["bubbles"] and slot >= 0 else 0))
      return self.pack_writes_xpcr(writes, routes) if self.active[XPCR_REGISTER] else writes
    pe_staging = {view["source_pe"]: (staging, view) for staging, view, _ in routes}
    c_mod = mods["c"]
    delay_map = (c_mod["delay_pe0"], c_mod["delay_pe1"], c_mod["delay_pe2"], c_mod["delay_pe3"])

    def sample_pe(pe, j):
      entry = pe_staging.get(pe)
      if entry is None:
        return 0
      staging, view = entry
      adj_j = j - (3 if delay_map[pe] else 0)
      slot = view["cyc"] + adj_j - view["bubbles"] - STAGING_LAG
      return self.staging_read(staging, slot) if adj_j >= view["bubbles"] and slot >= 0 else 0

    def eval_pe(pe, j):
      code = mods["routes"][pe]
      if code == 0:
        return sample_pe(pe, j)
      if code == 1:
        if pe < 2:
          return self.apply_modifier_unit(mods["unit0"], sample_pe(0, j), sample_pe(1, j), 0, pe == 0)
        return self.apply_modifier_unit(mods["unit1"], sample_pe(2, j), sample_pe(3, j), 1, pe == 2)
      use_nodelay = c_mod["unit0_nodelay"] if code == 2 else c_mod["unit1_nodelay"]
      dj = j if use_nodelay else j - 1
      u0 = self.apply_modifier_unit(mods["unit0"], sample_pe(0, dj), sample_pe(1, dj), 0, True)
      u1 = self.apply_modifier_unit(mods["unit1"], sample_pe(2, dj), sample_pe(3, dj), 1, True)
      if mods["unit0"]["sub_even"] and code in (2, 3):
        u0 = -u0
      if mods["unit1"]["sub_even"] and code in (2, 3):
        u1 = -u1
      val = u0 if (code == 2 and c_mod["select_unit0"]) else (u0 + u1)
      val += c_mod["bias"]
      return self.clamp_modifier(val, c_mod["clamp_width"], c_mod["clamp_unsigned"])

    writes = []
    for _, view, offsets in routes:
      pe = view["source_pe"]
      for j, address in offsets:
        writes.append((address, eval_pe(pe, j)))
    return self.pack_writes_xpcr(writes, routes) if self.active[XPCR_REGISTER] else writes

  def trigger(self):
    self.active[:] = self.registers
    self.run()

  def run(self):
    self.cycles = run_length(self.active)
    needed = self.cycles + STAGING_LAG
    if needed > len(self.staging[0]):
      extra = needed - len(self.staging[0])
      for lane in self.staging:
        lane.extend([0] * extra)
    self.simulate_fus({})
    for offset, value in self.collect_writes():
      self.scratchpad.write(offset, value)

  def clear_local_buffer(self):
    self.scratchpad.transfer(self.dmac[DMAC_SCRATCHPAD_OFFSET], [0] * self.transfer_count())

  def ring_to_scratchpad(self):
    words = self.get_memory(self.dmac[DMAC_MEMORY_ADDRESS], self.transfer_count())
    self.scratchpad.transfer(self.dmac[DMAC_SCRATCHPAD_OFFSET], words)

  def ring_to_memory(self):
    offset = self.dmac[DMAC_SCRATCHPAD_OFFSET]
    words = [self.scratchpad.read(offset + i) for i in range(self.transfer_count())]
    self.put_memory(self.dmac[DMAC_MEMORY_ADDRESS], words)

  def iteration_step(self):
    step = self.dmac[DMAC_ITERATION_STEP]
    if step == 0 or step % ITERATION_STEP_BYTES:
      raise ValueError(f"the iteration step {step} is not modeled (modeled: a multiple of {ITERATION_STEP_BYTES} bytes)")
    return step

  def iteration_addresses(self):
    dims = self.dmac[DMAC_COUNT]
    count, gap = (dims >> 16) + 1, (dims & 0xffff) + 1
    size = self.dmac[DMAC_GROUP_SIZE] + 1
    outer, inner = self.dmac[DMAC_GROUP_STEPS] >> 16, self.dmac[DMAC_GROUP_STEPS] & 0xffff
    offset = self.dmac[DMAC_SCRATCHPAD_OFFSET]
    if size > 1:
      if gap != 1:
        raise ValueError(f"the second count {gap - 1} of the iterations with a group of {size} words is not modeled")
      return [offset + i // size * outer + i % size * inner for i in range(count)]
    if outer or inner:
      raise ValueError(f"the group steps {outer}, {inner} with a group of one word are not modeled")
    return [offset + i * gap for i in range(count)]

  def repeat_to_scratchpad(self):
    dims = self.dmac[DMAC_COUNT]
    repetitions, words = (dims >> 16) + 1, (dims & 0xffff) + 1
    stream = self.get_memory(self.dmac[DMAC_MEMORY_ADDRESS], words) * repetitions
    size = self.dmac[DMAC_GROUP_SIZE] + 1
    outer, inner = self.dmac[DMAC_GROUP_STEPS] >> 16, self.dmac[DMAC_GROUP_STEPS] & 0xffff
    if len(stream) % size:
      raise ValueError(f"the {len(stream)} words of the repetitions are not a whole number of groups of {size} words, not modeled")
    offset = self.dmac[DMAC_SCRATCHPAD_OFFSET]
    for i, word in enumerate(stream):
      self.scratchpad.write(offset + i // size * outer + i % size * inner, word)

  def iterate_to_scratchpad(self):
    if self.dmac[DMAC_ITERATION_STEP] == 0:
      self.repeat_to_scratchpad()
      return
    step = self.iteration_step()
    addresses = self.iteration_addresses()
    for address, word in zip(addresses, self.get_memory(self.dmac[DMAC_MEMORY_ADDRESS], len(addresses), step)):
      self.scratchpad.write(address, word)

  def iterate_to_memory(self):
    if self.dmac[DMAC_ITERATION_STEP] == 0:
      raise ValueError("the iteration step 0 with a store is not modeled")
    step = self.iteration_step()
    addresses = self.iteration_addresses()
    self.put_memory(self.dmac[DMAC_MEMORY_ADDRESS], [self.scratchpad.read(address) for address in addresses], step)

  def subword_layout(self, width, basic=False):
    base, offset = self.dmac[DMAC_MEMORY_ADDRESS], self.dmac[DMAC_SCRATCHPAD_OFFSET]
    if width > 1 and base & (width - 1):
      raise ValueError(f"memory address {base:#x} is not aligned on {width} bytes")
    if basic:
      return [((base & PHYSICAL_MASK) + j * width, offset + j) for j in range(self.transfer_count())]
    dims, step = self.dmac[DMAC_COUNT], self.dmac[DMAC_ITERATION_STEP]
    iters, inner = (dims >> 16) + 1, (dims & 0xffff) + 1
    if width > 1 and step % width:
      raise ValueError(f"the {width * 8}-bit iteration step {step} is not modeled (modeled: a multiple of {width} bytes)")
    size, group_steps = self.dmac[DMAC_GROUP_SIZE] + 1, self.dmac[DMAC_GROUP_STEPS]
    outer, inner_step = group_steps >> 16, group_steps & 0xffff
    if size == 1 and (outer or inner_step):
      raise ValueError(f"the group steps {outer}, {inner_step} with a group of one word are not modeled")
    return [
      ((base & PHYSICAL_MASK) + it * step + j * width, offset + idx // size * outer + idx % size * inner_step if size > 1 else offset + idx)
      for it in range(iters) for j in range(inner) for idx in (it * inner + j,)
    ]

  def mem_to_16(self):
    for byte_addr, spad in self.subword_layout(ITERATION_STEP_HALVES):
      word = self.get_memory(byte_addr & ~3, 1)[0]
      half = (word >> ((byte_addr & 2) * 8)) & 0xffff
      self.scratchpad.write(spad, (half | 0xff0000) if half & 0x8000 else half)

  def mem_from_16(self):
    for byte_addr, spad in self.subword_layout(ITERATION_STEP_HALVES):
      word_addr = byte_addr & ~3
      shift = (byte_addr & 2) * 8
      half = self.scratchpad.read(spad) & 0xffff
      self.memory[word_addr] = (self.memory.get(word_addr, 0) & ~(0xffff << shift)) | (half << shift)

  def mem_to_8(self, basic=False):
    for byte_addr, spad in self.subword_layout(1, basic):
      word = self.get_memory(byte_addr & ~3, 1)[0]
      byte = (word >> ((byte_addr & 3) * 8)) & 0xff
      self.scratchpad.write(spad, (byte | 0xffff00) if byte & 0x80 else byte)

  def mem_from_8(self, basic=False):
    for byte_addr, spad in self.subword_layout(1, basic):
      word_addr = byte_addr & ~3
      shift = (byte_addr & 3) * 8
      byte = self.scratchpad.read(spad) & 0xff
      self.memory[word_addr] = (self.memory.get(word_addr, 0) & ~(0xff << shift)) | (byte << shift)

  def put_memory(self, address, words, step=4):
    first = self.memory_address(address)
    for i, word in enumerate(words):
      self.memory[first + step * i] = word & 0xffffffff

  def get_memory(self, address, count, step=4):
    first = self.memory_address(address)
    words = []
    missing = []
    for i in range(count):
      address = first + step * i
      word = self.memory.get(address)
      if word is None:
        word = 0
        if address >= EDRAM_BYTES:
          missing.append(address)
      words.append(word)
    if missing:
      self.warn(f"{len(missing)} words never written are read as 0 outside the eDRAM, the first at {missing[0]:#x}")
    return words

  def warn(self, message):
    if message not in self.warnings:
      self.warnings.append(message)

  def memory_address(self, address):
    if address & 3:
      raise ValueError(f"memory address {address:#x} is not aligned on 4 bytes")
    return address & PHYSICAL_MASK

  def read_words(self, offsets):
    return [0 if offset is None else self.scratchpad.read(offset) for offset in offsets]

  def read_stream(self, kind, buffer):
    offsets = stream_offsets(self.active, kind, buffer, self.warn)
    return None if offsets is None else self.read_words(offsets)

  def synced_words(self):
    words = {}
    for staging, view, offsets in self.active_writes():
      if not view["sync"]:
        continue
      for j, address in offsets:
        words[address] = (staging, view, j)
    return words

  def synced_reader(self, words):
    def synced(address, cycle):
      found = words.get(address)
      if found is None:
        return None
      staging, view, j = found
      if j < view["bubbles"]:
        return 0
      slot = view["cyc"] + j - view["bubbles"] - STAGING_LAG
      if slot < 0:
        return 0
      return self.staging_read(staging, slot) if slot - STAGING_LAG < cycle else None
    return synced

  def load_context(self, words):
    if len(words) != CONTEXT_WORDS:
      raise ValueError(f"a context has {CONTEXT_WORDS} words, not {len(words)}")
    self.registers[:] = [word & 0xffffffff for word in words[:REGISTER_COUNT]]
