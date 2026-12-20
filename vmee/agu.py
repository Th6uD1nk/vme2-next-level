from math import lcm

from vmee.fu import signed32
from vmee.memory import BASE_OFFSET, BUFFER_WORDS, TOP_OFFSET
from vmee.registers import END_TOKEN, FORMAT0_HOLD_ZERO, FORMAT0_REVERSE_INNER, RING_TOKEN, SKEW_REGISTER, SYNC_MINIMUM, XPCR_REGISTER, agu_view, decode_skew, decode_xpcr, routing_view


HALF_WORDS = BUFFER_WORDS // 2


def mode4_offsets(view):
  step = view["step"] & (BUFFER_WORDS - 1)
  return [view["offset"] + i * step for i in range(view["elements"])]


def masked_agu_offsets(view, warn=lambda message: None):
  effective = view["effective_mode"]
  use_count, use_inner0, use_inner1 = view["use_count"], view["use_inner0"], view["use_inner1"]
  c_step = view["parent_step"] & (BUFFER_WORDS - 1)
  c_lim = view["parent_count"]
  if effective == 4:
    if c_step == 0 and c_lim > 0:
      warn(f"mode {view['mode']:#x} with COUNT step 0 and limit {c_lim} can stall on PSP hardware")
    elif c_step > 0 and (c_step & 1) == 0 and (c_lim & 1) == 1:
      warn(f"mode {view['mode']:#x} with even COUNT step {c_step} and odd limit {c_lim} can stall on PSP hardware")
    return mode4_offsets(view)
  i0_step, i0_lim = view["inner_count"], view["inner_step"]
  i1_step, i1_lim = view["inner1_hi"], view["inner1_lo"]
  if view["hold_zero"] and effective == 2:
    return [view["offset"]] * (c_lim + 1)
  if effective == 6 and view["repeat"] and view["reverse_inner"] and i0_lim >= 0:
    period = i0_lim + 1
    blocks = (c_lim // period) + 1
    offsets = []
    for k in range(c_lim + 1):
      b = k // period
      r = k % period
      if view["reverse"]:
        b = (blocks - 1) - b
        r = (period - 1) - r
      else:
        b = b
      idx = b * c_step + r * i0_step
      offsets.append(view["offset"] + idx)
    return offsets
  total = c_lim + 1
  offsets = []
  for k in range(total):
    idx = 0
    if use_count:
      idx += (k * c_step) % (c_lim + 1)
    if use_inner0:
      idx += (k * i0_step) % (i0_lim + 1)
    if use_inner1:
      idx += (k * i1_step) % (i1_lim + 1)
    offsets.append(view["offset"] + idx)
  return offsets


AGU_MODES = {m: (mode4_offsets if m == 4 else masked_agu_offsets) for m in range(16)}


def write_agu(registers, bank, half=0):
  routes = routing_view(registers, "write")
  if routes[4]["extended"]:
    return None
  low = routes[bank]
  gate = routes[bank + 4 * half]
  if gate["disabled"]:
    return None
  driver = low["driver"]
  view = agu_view(registers, driver, "write")
  if not view["enabled"]:
    return None
  if view["format0_other"] or view["repeat"]:
    raise ValueError(f"the formats {view['format0']:#x}, {view['format1']:#x} of the write AGU of pe{driver} are not modeled (modeled: only the 12 low bits of the first, the bubbles, and 0 or {END_TOKEN:#x}, the sync, for the second)")
  f1 = view["format1_info"]
  if view["format1"] not in (0, END_TOKEN) and not (f1["bitrev"] or f1["decim_block"] or f1["last_only"] or f1["mask_offset"] or f1["override_offset"]):
    raise ValueError(f"the formats {view['format0']:#x}, {view['format1']:#x} of the write AGU of pe{driver} are not modeled (modeled: only the 12 low bits of the first, the bubbles, and 0 or {END_TOKEN:#x}, the sync, for the second)")
  view["sync"] = view["format1"] == END_TOKEN
  view["half"] = half
  view["extended"] = low["extended"]
  view["nibble"] = gate["nibble"]
  view["source_pe"] = driver if low["extended"] else bank
  if view["sync"] and 6 - view["cyc"] + view["bubbles"] < SYNC_MINIMUM:
    raise ValueError(f"the sync of the write AGU of pe{driver} needs 6 - cyc + bubbles of at least {SYNC_MINIMUM}, it has {6 - view['cyc'] + view['bubbles']}")
  return driver, view


def write_routes(registers):
  if routing_view(registers, "write")[4]["extended"]:
    return []
  routes = []
  for bank in range(4):
    for half in (0, 1):
      found = write_agu(registers, bank, half)
      if found is not None:
        routes.append((bank, *found))
  return routes


def run_length(registers):
  return max((view["cyc"] + view["elements"] for _, _, view in write_routes(registers)), default=0)


def bitrev(value, bits):
  out = 0
  for _ in range(bits):
    out = (out << 1) | (value & 1)
    value >>= 1
  return out


def apply_format1(offsets, view):
  f1 = view["format1_info"]
  if not view["format1"]:
    return offsets
  base_offset = (view["format0"] & 0xffff) if f1["override_offset"] else view["offset"]
  if view["mode"] == 0xc and f1["low"] > 0 and not f1["bitrev"]:
    mod = f1["low"]
    step = view["parent_step"] & (BUFFER_WORDS - 1)
    return [base_offset + ((i * step) % mod) for i in range(len(offsets))]
  result = offsets
  if f1["mask_offset"]:
    add_f0 = (view["format0"] & 0xffff) if f1["end_token"] else 0
    mask = base_offset & (BUFFER_WORDS - 1)
    result = [((val - view["offset"]) + add_f0) & mask for val in result]
  elif f1["override_offset"]:
    result = [(val - view["offset"]) + base_offset for val in result]
  if f1["bitrev"]:
    bits = f1["low"] & 0xf
    if bits > 0:
      span = 1 << bits
      result = [base_offset + (bitrev(i & (span - 1), bits) | (i & ~(span - 1))) for i in range(len(result))]
  return result


def write_offsets(pe, driver, view):
  label = f"the write AGU of pe{driver}"
  if view["mode"] not in AGU_MODES:
    raise ValueError(f"the mode {view['mode']} of {label} is not modeled (modeled: {', '.join(str(mode) for mode in AGU_MODES)})")
  offsets = AGU_MODES[view["mode"]](view)
  offsets = apply_format1(offsets, view)
  if view["reverse"]:
    offsets = offsets[::-1]
  first = BASE_OFFSET + pe * BUFFER_WORDS
  half = bool(view["half"])
  f1 = view["format1_info"]
  last_j = len(offsets) - 1
  block_len = (view["inner_step"] + 1) if (view["use_inner0"] and view["inner_step"] >= 0) else 0
  result = []
  for j, raw in enumerate(offsets):
    if f1["last_only"] and j != last_j:
      continue
    if f1["decim_block"] and block_len > 0 and ((j + 1) % block_len) != 0:
      continue
    if view["extended"] and (raw >> 11 & 3) != pe:
      continue
    inside = raw & (BUFFER_WORDS - 1)
    if (inside >= HALF_WORDS) != half:
      continue
    result.append((j, first + inside))
  return result


def half_read_view(registers, kind, buffer, route):
  driver = route["driver"]
  view = agu_view(registers, driver, kind)
  if not view["enabled"]:
    if route["disabled"] or route["extended"]:
      return None
    raise ValueError(f"the {kind} AGU of pe{driver}, that drives {kind}{buffer}, is not enabled")
  label = f"the {kind} AGU of pe{driver}"
  allowed_f0 = view["format0_other"] & ~(FORMAT0_HOLD_ZERO | FORMAT0_REVERSE_INNER)
  f1 = view["format1_info"]
  f1_allowed = f1["bitrev"] or f1["mask_offset"] or f1["override_offset"] or (view["mode"] == 0xc and f1["low"] > 0)
  f0_low_allowed = f1["override_offset"] or (f1["mask_offset"] and f1["end_token"])
  if (view["bubbles"] and not f0_low_allowed) or allowed_f0 or (view["format1"] and not f1_allowed):
    raise ValueError(f"the formats {view['format0']:#x}, {view['format1']:#x} of {label} are not modeled (modeled: 0 and {RING_TOKEN:#x} for the first, 0 for the second)")
  return label, view


def read_view(registers, kind, buffer):
  if kind not in ("top", "base"):
    raise ValueError(f"unknown read agu '{kind}' (top, base)")
  if not 0 <= buffer <= 3:
    raise ValueError(f"{kind}{buffer}: buffer out of range ({kind}0 to {kind}3)")
  routes = routing_view(registers, kind)
  halves = (routes[buffer], routes[4 + buffer])
  for route in halves:
    if not route["disabled"]:
      return half_read_view(registers, kind, buffer, route)
  for route in halves:
    found = half_read_view(registers, kind, buffer, route)
    if found is not None:
      return found
  return None


def ring_offsets(view):
  return [view["offset"] + i * view["inner_step"] for i in range(view["inner_count"] + 1)]


def ring_active(view):
  return view["repeat"] and view["inner_step"] != 0


def mode2_offsets(view, label, warn):
  step, count = view["parent_step"], view["parent_count"]
  inner_step, inner_count = view["inner_step"], view["inner_count"]
  if view["hold_zero"]:
    return [view["offset"]] * (count // (step or 1) + 1)
  if step == 0:
    warn(f"{label} has the step 0 in the register COUNT in the mode 2: not measured on the PSP, the count is read as a number of words")
    step = 1
  elif count % step:
    warn(f"{label} has the count {count} with the step {step}: a count that is not a multiple of its step, seen to stop the ME on the PSP, the range is rounded down")
  words = count // step + 1
  if inner_step == 0:
    if inner_count or step != 1:
      warn(f"{label} has an inner0 with a count and no step, or a step other than 1 without a ring in the mode 2: not measured on the PSP, the first word is read")
    offsets = [view["offset"]]
  elif inner_count % inner_step:
    warn(f"{label} has the inner0 count {inner_count} with the step {inner_step}: a count that is not a multiple of its step, seen to stop the ME on the PSP, the ring is rounded down")
    offsets = None
  else:
    offsets = None
  if offsets is None:
    if view["repeat"]:
      ring = inner_count // inner_step + 1
      offsets = [view["offset"] + n % ring * inner_step for n in range(lcm(words, ring))]
    else:
      if inner_step != 1 or step != 1:
        warn(f"{label} has no ring with a step other than 1 in the mode 2: not measured on the PSP, the reads are linear with the step of inner0")
      offsets = [view["offset"] + n * inner_step for n in range(words)]
  if view["reverse"]:
    warn(f"{label} reverses the order in the mode 2: not measured on the PSP, the reads are reversed")
    offsets = offsets[::-1]
  return offsets


def stream_ring(registers, kind, buffer):
  found = read_view(registers, kind, buffer)
  return found is not None and found[1]["mode"] != 2 and ring_active(found[1])


def stream_offsets(registers, kind, buffer, warn=lambda message: None):
  found = read_view(registers, kind, buffer)
  if found is None:
    return None
  label, view = found
  group = TOP_OFFSET if kind == "top" else BASE_OFFSET
  first = group + buffer * BUFFER_WORDS
  if view["mode"] == 2:
    offsets = mode2_offsets(view, label, warn)
  elif ring_active(view) and not view["reverse_inner"]:
    if view["mode"] not in AGU_MODES:
      raise ValueError(f"the mode {view['mode']} of {label} is not modeled with the ring (modeled: {', '.join(str(mode) for mode in AGU_MODES)})")
    if view["reverse"]:
      raise ValueError(f"{label} reverses the order with the ring, not modeled")
    offsets = ring_offsets(view)
  elif view["mode"] in AGU_MODES:
    if view["mode"] == 4:
      offsets = apply_format1(AGU_MODES[4](view), view)
      if view["reverse"]:
        offsets = offsets[::-1]
    else:
      offsets = apply_format1(masked_agu_offsets(view, warn), view)
      if view["reverse"] and not (view["effective_mode"] == 6 and view["repeat"] and view["reverse_inner"]):
        offsets = offsets[::-1]
  else:
    raise ValueError(f"the mode {view['mode']} of {label} is not modeled (modeled: {', '.join(str(mode) for mode in AGU_MODES)})")
  routes = routing_view(registers, kind)
  low_disabled = routes[buffer]["disabled"]
  high_disabled = routes[4 + buffer]["disabled"]
  result = []
  for inside in offsets:
    if inside >= BUFFER_WORDS:
      inside &= BUFFER_WORDS - 1
    if first + inside < group:
      result.append(None)
    elif inside < HALF_WORDS:
      result.append(first + (HALF_WORDS - 1 if low_disabled else inside))
    else:
      result.append(first + (BUFFER_WORDS - 1 if high_disabled else inside))
  return result


def stream_cyc(registers, kind, buffer):
  found = read_view(registers, kind, buffer)
  return 0 if found is None else found[1]["cyc"]


def xpcr_unpack_stream(stream, mode):
  if mode == 0 or not stream:
    return stream
  last_lo = stream[-1] & 0xffff
  b_stream = []
  for w in stream:
    lo = w & 0xffff
    b_stream.append(lo & 0xff)
    b_stream.append((lo >> 8) & 0xff)
  out = []
  if mode == 1:
    out = [last_lo, last_lo, last_lo]
    for k in range(len(stream)):
      b0 = b_stream[k] if k < len(b_stream) else 0
      b1 = b_stream[k + 1] if k + 1 < len(b_stream) else 0
      out.append((b1 << 8) | b0)
    return out[:len(stream)]
  if mode == 2:
    return [last_lo] * len(stream)
  if mode == 3:
    out = [last_lo, last_lo, last_lo]
    for k in range(len(stream)):
      b = b_stream[k] if k < len(b_stream) else 0
      out.append((b << 8) | b)
    return out[:len(stream)]
  if mode == 4:
    lb = last_lo & 0xff
    return ([(lb << 8) | lb] + b_stream)[:len(stream)]
  if mode == 5:
    return ([(last_lo >> 8) & 0xff] + b_stream)[:len(stream)]
  nibs = []
  for b in b_stream:
    nibs.append(b & 0xf)
    nibs.append((b >> 4) & 0xf)
  if mode == 6:
    return ([(last_lo >> 8) & 0xff] + nibs)[:len(stream)]
  snibs = [n - 16 if n & 8 else n for n in nibs]
  return ([0] + snibs)[:len(stream)]


def stream_at(emulator, kind, buffer, cycle, cache, synced=None):
  if cycle < 0:
    raise ValueError(f"cycle {cycle} is before the start of the run")
  skew_val = emulator.active[SKEW_REGISTER]
  if skew_val and kind in ("top", "base") and 0 <= buffer <= 3:
    slot = decode_skew(skew_val)[kind]["slots"][buffer]
    if slot["broadcast"]:
      buffer = slot["src"]
      delay = slot["delay"]
      if cycle < delay:
        return signed32(getattr(emulator, "last_reads", {}).get((kind, buffer), 0))
      cycle -= delay
  key = (kind, buffer)
  if key not in cache:
    offsets = stream_offsets(emulator.active, kind, buffer, emulator.warn)
    words = None if offsets is None else emulator.read_words(offsets)
    xpcr_val = emulator.active[XPCR_REGISTER]
    if words is not None and xpcr_val and kind in ("top", "base") and 0 <= buffer <= 3:
      mode = decode_xpcr(xpcr_val)[kind][buffer]
      if mode:
        words = xpcr_unpack_stream(words, mode)
    cache[key] = (offsets, words, stream_ring(emulator.active, kind, buffer), stream_cyc(emulator.active, kind, buffer))
  offsets, stream, ring, cyc = cache[key]
  if stream is None:
    return 0
  if cycle < cyc:
    return signed32(getattr(emulator, "last_reads", {}).get(key, 0))
  step = cycle - cyc
  if ring:
    index = step % len(stream)
  elif step >= len(stream):
    return signed32(stream[-1])
  else:
    index = step
  if synced is not None and offsets[index] is not None:
    word = synced(offsets[index], cycle)
    if word is not None:
      return signed32(word)
  return signed32(stream[index])
