from functools import lru_cache
from itertools import combinations

from vmeg.operations import FAT_FALLBACKS, OPERATIONS, slots
from vmeg.pattern import ZERO, match, parse_pattern, without

OPERATION_NODES = ("bin", "not", "neg", "call", "cond")


@lru_cache(maxsize=None)
def reduced(text, zeroed):
  return without(parse_pattern(text), zeroed)


def zeroings(constants):
  for size in range(len(constants) + 1):
    yield from combinations(constants, size)


def operands_ok(bound, roles):
  for name, role in roles.items():
    if role != "number" and (name not in bound or (role == "operand" and bound[name][0] in OPERATION_NODES)):
      return False
  return True


def in_ranges(bound, ranges):
  return all(bound[name][0] == "param" or ((low is None or low <= bound[name][1]) and (high is None or bound[name][1] <= high)) for name, (low, high) in ranges.items())


def bind_entry(tree, specification):
  roles = dict(specification["arguments"])
  constants = tuple(name for name, role in roles.items() if role == "number")
  texts = (specification["pattern"], *specification.get("aliases", ()))
  for zeroed in zeroings(constants):
    for text in texts:
      pattern = reduced(text, zeroed)
      if pattern[0] in ("name", "num"):
        continue
      bound = match(pattern, tree, set(constants) - set(zeroed))
      if bound is not None and operands_ok(bound, roles):
        found = {**bound, **{name: ZERO for name in zeroed}}
        if in_ranges(found, specification.get("where", {})):
          return found
  return None


def candidates(tree, operations=OPERATIONS):
  found = []
  for kind, specification in operations.items():
    bound = bind_entry(tree, specification)
    if bound is not None:
      found.append((kind, bound))
  return found


def unwrap(tree):
  while True:
    if tree[0] == "call" and (tree[1] == "sat" and len(tree[2]) == 2 or tree[1] == "round" and len(tree[2]) == 1):
      tree = tree[2][0]
    elif tree[0] == "bin" and tree[1] in (">>", "<<"):
      tree = tree[2]
    else:
      return tree


def cost(kind, bound, operations, memo=None):
  specification = operations[kind]
  total = slots(specification)
  for name, role in specification["arguments"]:
    if role == "source" and bound[name][0] in OPERATION_NODES:
      inner = select(unwrap(bound[name]), operations, memo)
      if inner is None:
        return None
      total += inner[2]
  return total


def select(tree, operations=OPERATIONS, memo=None):
  if memo is None:
    memo = {}
  key = id(tree)
  if key in memo:
    return memo[key]
  best = None
  for kind, bound in candidates(tree, operations):
    total = cost(kind, bound, operations, memo)
    if total is not None and (best is None or total < best[2]):
      best = (kind, bound, total)
  memo[key] = best
  return best


def usable(operations, compat):
  return {kind: specification for kind, specification in operations.items() if not specification.get("auxiliary") and not (compat == "fat" and specification.get("not_portable") and kind not in FAT_FALLBACKS)}


def choose_opcode(tree, compat, operations=OPERATIONS):
  found = select(tree, usable(operations, compat))
  if found is None:
    anywhere = select(tree, operations)
    if anywhere is not None:
      if compat == "fat" and anywhere[0] in FAT_FALLBACKS:
        return anywhere
      raise ValueError(f"{anywhere[0]} does not work on the fat and nothing replaces it")
  return found
