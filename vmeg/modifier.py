from vmeg.expr import fold

DELAY_BITS = {"delay0": 1 << 2, "delay1": 1 << 3, "delay2": 1 << 0, "delay3": 1 << 1}


def flatten_sum(expr):
  if expr[0] == "bin" and expr[1] == "+":
    return flatten_sum(expr[2]) + flatten_sum(expr[3])
  return [expr]


def unwrap_unit_ops(expr):
  add_one = False
  post_shift = False
  cur = expr
  if cur[0] == "bin" and cur[1] == ">>":
    if cur[3][0] != "num" or cur[3][1] != 1:
      raise ValueError(".post shift only supports '>> 1'")
    post_shift = True
    cur = cur[2]
  if cur[0] == "bin" and cur[1] == "+":
    if cur[3][0] == "num" and cur[3][1] == 1:
      add_one = True
      cur = cur[2]
    elif cur[2][0] == "num" and cur[2][1] == 1:
      add_one = True
      cur = cur[3]
  return cur, add_one, post_shift


def pe_names(terms):
  if not all(t[0] == "name" and t[1] in ("pe0", "pe1", "pe2", "pe3") for t in terms):
    return None
  return [t[1] for t in terms]


def encode_pe_expr(pe, expr, state):
  core, add_one, post_shift = unwrap_unit_ops(expr)
  unit_idx = 0 if pe < 2 else 1
  if core[0] == "name" and core[1] == f"pe{pe}":
    if add_one or post_shift:
      raise ValueError(f".post.pe{pe}: +1 and >>1 require a pair butterfly expression")
    state["routes"][pe] = 0
    return
  if core[0] == "bin" and core[1] == "-":
    if core[2][0] == "name" and core[3][0] == "name":
      even_name = f"pe{unit_idx * 2}"
      odd_name = f"pe{unit_idx * 2 + 1}"
      if core[2][1] == even_name and core[3][1] == odd_name:
        bit = (1 << 11) if pe == unit_idx * 2 else (1 << 8)
        state["units"][unit_idx] |= bit
        if add_one:
          state["units"][unit_idx] |= 1 << 16
        if post_shift:
          state["units"][unit_idx] |= 1 << 17
        state["routes"][pe] = 1
        return
    raise ValueError(f".post.pe{pe}: subtraction must be pe{unit_idx * 2} - pe{unit_idx * 2 + 1}")
  terms = pe_names(flatten_sum(core))
  if terms is None:
    raise ValueError(f".post.pe{pe}: unsupported modifier expression")
  term_set = set(terms)
  pair_set = {f"pe{unit_idx * 2}", f"pe{unit_idx * 2 + 1}"}
  if len(terms) == 2 and term_set == pair_set:
    if add_one:
      state["units"][unit_idx] |= 1 << 16
    if post_shift:
      state["units"][unit_idx] |= 1 << 17
    state["routes"][pe] = 1
    return
  if len(terms) == 4 and term_set == {"pe0", "pe1", "pe2", "pe3"}:
    if add_one or post_shift:
      raise ValueError(f".post.pe{pe}: +1 and >>1 are not supported on global sum")
    state["routes"][pe] = 2
    return
  raise ValueError(f".post.pe{pe}: expression does not match bypass, pair, or global butterfly")


def encode_post(items, env):
  state = {"units": [0, 0], "routes": [0, 0, 0, 0], "c": 0}
  raw = {"rawA": None, "rawB": None, "rawC": None}
  seen = set()
  for name, expr, line in items:
    if name in seen:
      raise ValueError(f"line {line}: duplicate '.{name}' in .post")
    seen.add(name)
    folded = fold(expr, env)
    if name in ("rawA", "rawB", "rawC"):
      if folded[0] != "num":
        raise ValueError(f"line {line}: '.{name}' must be a constant number")
      raw[name] = folded[1] & 0xffffffff
    elif name in ("pe0", "pe1", "pe2", "pe3"):
      encode_pe_expr(int(name[2]), folded, state)
    elif name in ("clamp", "uclamp"):
      if folded[0] != "num" or not 1 <= folded[1] <= 24:
        raise ValueError(f"line {line}: '.{name}' width must be a number from 1 to 24")
      bits = (folded[1] << 18) | ((1 << 24) if name == "uclamp" else 0)
      state["units"][0] |= bits
      state["units"][1] |= bits
      state["c"] |= bits
    elif name in ("hold0", "hold1"):
      if folded[0] != "num" or folded[1] not in (0, 1):
        raise ValueError(f"line {line}: '.{name}' takes true or false")
      if folded[1]:
        state["units"][int(name[4])] |= 1 << 29
    elif name in DELAY_BITS:
      if folded[0] != "num" or folded[1] not in (0, 1):
        raise ValueError(f"line {line}: '.{name}' takes true or false")
      if folded[1]:
        state["c"] |= DELAY_BITS[name]
    elif name == "bias":
      if folded[0] != "num" or not 0 <= folded[1] <= 3:
        raise ValueError(f"line {line}: '.bias' must be a number from 0 to 3")
      state["c"] |= folded[1] << 14
    else:
      raise ValueError(f"line {line}: unknown '.{name}' in .post")
  route_byte = (state["routes"][0] << 6) | (state["routes"][1] << 4) | (state["routes"][2] << 2) | state["routes"][3]
  mod_a = raw["rawA"] if raw["rawA"] is not None else (state["units"][0] | route_byte)
  mod_b = raw["rawB"] if raw["rawB"] is not None else state["units"][1]
  mod_c = raw["rawC"] if raw["rawC"] is not None else state["c"]
  return mod_a & 0xffffffff, mod_b & 0xffffffff, mod_c & 0xffffffff
