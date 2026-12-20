DATAPATH_BASE = 0x440f8000
REGISTER_COUNT = 106
CONTEXT_WORDS = 112
FU_KINDS = {"primary": 0, "secondary": 4}
FU_OPERAND_REGISTERS = {"primary": 8, "secondary": 16}
MUX_FRONT_SHIFT = 27
MUX_BACK_SHIFT = 22
SWEN_REGISTER = 27
XPCR_REGISTER = 31
SKEW_REGISTER = 32
MODIFIER_A_REGISTER = 24
MODIFIER_B_REGISTER = 25
MODIFIER_C_REGISTER = 26
RING_TOKEN = 0x20000
FORMAT0_HOLD_ZERO = 1 << 16
FORMAT0_BUBBLES_MASK = 0xfff
FORMAT0_REVERSE = 1 << 28
FORMAT0_REVERSE_INNER = 1 << 29
END_TOKEN = 0x200000
FORMAT1_LOW_MASK = 0xffff
FORMAT1_MASK_OFFSET = 1 << 22
FORMAT1_OVERRIDE_OFFSET = 0x01800000
FORMAT1_DECIM_BLOCK = 1 << 26
FORMAT1_LAST_ONLY = 1 << 27
FORMAT1_BITREV = 1 << 29
AGU_MODE_ALIASES = {8: 4, 9: 6, 10: 6, 11: 7, 12: 7, 13: 7, 14: 7, 15: 7}
SYNC_MINIMUM = 7
ROUTING_REGISTERS = {"top": 28, "base": 29, "write": 30}
AGU_FIRST_REGISTER = 33
AGU_REGISTERS_PER_PE = 18
AGU_KINDS = {"top": 0, "base": 6, "write": 12}
AGU_FIELDS = {"mode": 0, "count": 1, "inner0": 2, "inner1": 3, "format0": 4, "format1": 5}


def agu_register(pe, agu, field):
  if not 0 <= pe <= 3:
    raise ValueError(f"pe{pe}: processing element out of range (pe0 to pe3)")
  if agu not in AGU_KINDS:
    raise ValueError(f"unknown agu '{agu}' ({', '.join(AGU_KINDS)})")
  if field not in AGU_FIELDS:
    raise ValueError(f"unknown agu register '{field}' ({', '.join(AGU_FIELDS)})")
  return AGU_FIRST_REGISTER + AGU_REGISTERS_PER_PE * pe + AGU_KINDS[agu] + AGU_FIELDS[field]


def decode_count(value):
  return value >> 16, (value & 0xffff) + 1


def decode_mode(value):
  return bool(value >> 31), (value >> 24) & 0xf, value & 0x70ffffff


def decode_agu_mode_mask(mode):
  effective = AGU_MODE_ALIASES.get(mode, mode)
  return effective, bool(effective & 4), bool(effective & 2), bool(effective & 1)


def decode_format0(value):
  return {
    "bubbles": value & FORMAT0_BUBBLES_MASK,
    "hold_zero": bool(value & FORMAT0_HOLD_ZERO),
    "repeat": bool(value & RING_TOKEN),
    "reverse": bool(value & FORMAT0_REVERSE),
    "reverse_inner": bool(value & FORMAT0_REVERSE_INNER),
    "format0_other": value & ~(FORMAT0_BUBBLES_MASK | RING_TOKEN | FORMAT0_REVERSE) & 0xffffffff,
  }


def decode_format1(value):
  known = FORMAT1_LOW_MASK | END_TOKEN | FORMAT1_MASK_OFFSET | FORMAT1_OVERRIDE_OFFSET | FORMAT1_DECIM_BLOCK | FORMAT1_LAST_ONLY | FORMAT1_BITREV
  return {
    "low": value & FORMAT1_LOW_MASK,
    "end_token": bool(value & END_TOKEN),
    "mask_offset": bool(value & FORMAT1_MASK_OFFSET),
    "override_offset": (value & FORMAT1_OVERRIDE_OFFSET) == FORMAT1_OVERRIDE_OFFSET,
    "decim_block": bool(value & FORMAT1_DECIM_BLOCK),
    "last_only": bool(value & FORMAT1_LAST_ONLY),
    "bitrev": bool(value & FORMAT1_BITREV),
    "format1_other": value & ~known & 0xffffffff,
  }


def decode_inner(value):
  return value >> 16, value & 0xffff


def decode_offset_cyc(rest):
  offset = rest & 0xffff
  if offset & 0x8000:
    offset -= 0x10000
  return offset, (rest >> 16) & 0xff


def agu_view(registers, pe, agu):
  enabled, mode, rest = decode_mode(registers[agu_register(pe, agu, "mode")])
  effective_mode, use_count, use_inner0, use_inner1 = decode_agu_mode_mask(mode)
  step, elements = decode_count(registers[agu_register(pe, agu, "count")])
  offset, cyc = decode_offset_cyc(rest)
  count_register = registers[agu_register(pe, agu, "count")]
  inner_count, inner_step = decode_inner(registers[agu_register(pe, agu, "inner0")])
  inner1_hi, inner1_lo = decode_inner(registers[agu_register(pe, agu, "inner1")])
  if mode == 2:
    step, elements = inner_count, inner_step + 1
    inner_count, inner_step = inner_step, step
  format0 = registers[agu_register(pe, agu, "format0")]
  format1 = registers[agu_register(pe, agu, "format1")]
  return {"enabled": enabled, "mode": mode, "effective_mode": effective_mode, "use_count": use_count, "use_inner0": use_inner0, "use_inner1": use_inner1, "offset": offset, "cyc": cyc, "step": step, "elements": elements,
    "parent_step": count_register >> 16, "parent_count": count_register & 0xffff, "inner_count": inner_count, "inner_step": inner_step, "inner1_hi": inner1_hi, "inner1_lo": inner1_lo, "format0": format0, **decode_format0(format0),
    "format1": format1, "format1_info": decode_format1(format1)}


def decode_swen(value):
  return [bool(value >> (31 - pe) & 1) for pe in range(4)]


def output_fu(value, pe):
  if not 0 <= pe <= 3:
    raise ValueError(f"pe{pe}: processing element out of range (pe0 to pe3)")
  return "secondary" if decode_swen(value)[pe] else "primary"


def decode_routing(value):
  return [value >> (4 * n) & 0xf for n in range(8)]


def decode_routing_nibble(nibble):
  return {"nibble": nibble, "driver": nibble & 3, "disabled": bool(nibble & 4), "extended": bool(nibble & 8)}


def routing_view(registers, kind):
  if kind not in ROUTING_REGISTERS:
    raise ValueError(f"unknown routing '{kind}' ({', '.join(ROUTING_REGISTERS)})")
  return [decode_routing_nibble(nibble) for nibble in decode_routing(registers[ROUTING_REGISTERS[kind]])]


def fu_register(pe, kind):
  if not 0 <= pe <= 3:
    raise ValueError(f"pe{pe}: processing element out of range (pe0 to pe3)")
  if kind not in FU_KINDS:
    raise ValueError(f"unknown fu '{kind}' ({', '.join(FU_KINDS)})")
  return FU_KINDS[kind] + pe


def decode_selector(value):
  if 16 <= value <= 23:
    return f"STAGING_{value - 16}"
  if value < 16 and value % 2 == 0:
    return f"{'BASE' if value & 8 else 'TOP'}_{value >> 1 & 3}"
  return f"UNKNOWN_{value}"


def decode_mux(register):
  return decode_selector(register >> MUX_FRONT_SHIFT & 0x1f), decode_selector(register >> MUX_BACK_SHIFT & 0x1f)


def decode_fu(register):
  front, back = decode_mux(register)
  return {
    "front": front,
    "back": back,
    "opcode": register >> 12 & 0x3ff,
    "sat": register >> 7 & 0x1f,
    "round": register >> 6 & 1,
    "k": register & 0x3f,
  }


def decode_modifier_unit(value):
  return {
    "sub_odd": bool(value & (1 << 8)),
    "sub_even": bool(value & (1 << 11)),
    "bypass": bool(value & (1 << 15)),
    "add_one": bool(value & (1 << 16)),
    "post_shift": bool(value & (1 << 17)),
    "clamp_width": (value >> 18) & 0x1f,
    "clamp_unsigned": bool(value & (1 << 24)),
    "hold": bool(value & (1 << 29)),
    "pre_bias": (value >> 30) & 0x3,
  }


def decode_modifier_routes(value):
  return [(value >> (6 - 2 * pe)) & 0x3 for pe in range(4)]


def decode_modifier_c(value):
  return {
    "delay_pe2": bool(value & (1 << 0)),
    "delay_pe3": bool(value & (1 << 1)),
    "delay_pe0": bool(value & (1 << 2)),
    "delay_pe1": bool(value & (1 << 3)),
    "select_unit0": bool(value & (1 << 13)),
    "bias": (value >> 14) & 0x3,
    "clamp_width": (value >> 18) & 0x1f,
    "clamp_unsigned": bool(value & (1 << 24)),
    "unit1_nodelay": bool(value & (1 << 28)),
    "unit0_nodelay": bool(value & (1 << 29)),
  }


def modifiers_view(registers):
  mod_a = registers[MODIFIER_A_REGISTER]
  mod_b = registers[MODIFIER_B_REGISTER]
  mod_c = registers[MODIFIER_C_REGISTER]
  return {
    "routes": decode_modifier_routes(mod_a),
    "unit0": decode_modifier_unit(mod_a),
    "unit1": decode_modifier_unit(mod_b),
    "c": decode_modifier_c(mod_c),
    "active": bool(mod_a or mod_b or mod_c),
  }


def decode_skew_half(value):
  src_idx = (value >> 12) & 0x3
  slots = []
  for pe in range(4):
    code = (value >> (3 * pe)) & 0x7
    if code & 4:
      slots.append({"broadcast": True, "src": src_idx, "delay": 1 + (code & 3)})
    else:
      slots.append({"broadcast": False, "src": pe, "delay": 0})
  return {"src_idx": src_idx, "slots": slots}


def decode_skew(value):
  return {
    "base": decode_skew_half(value & 0xffff),
    "top": decode_skew_half((value >> 16) & 0xffff),
    "active": bool(value & 0x3fff3fff),
  }


def decode_xpcr(value):
  return {
    "top": [(value >> (29 - 3 * pe)) & 0x7 for pe in range(4)],
    "base": [(value >> (17 - 3 * pe)) & 0x7 for pe in range(4)],
    "write_pack": [bool((value >> (3 - pe)) & 1) for pe in range(4)],
    "active": bool(value & 0xffffff0f),
  }
