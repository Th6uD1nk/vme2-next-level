import argparse
import os
import re
import sys
import time

from vmeg.blocks import find_blocks, kernel_name
from vmeg.cache import cache_path, compiler_tag, kernel_hash, load_cache, save_cache
from vmeg.host import BUFFER_TYPE, is_pointer, build_only, call_edits, canonical_transfer_helpers, check_buffers, check_decorators, check_local_sources, check_params, params_by_kernel, definition_edits, line_indent, memories_by_kernel, memory_edits, on_process_edit, passthrough
from vmeg.kernel import block_statement_records, build_kernel, declare_struct_types, generate
from vmeg.listing import kernel_operation_lines
from vmeg.vmecalls import finish_calls
from vmeg.names import SUFFIXES
from vmeg.unroll import remove_unroll_marks, unroll_loops
from vmeg.variants import expand_variants
from vmeg.operations import format_operations
from vmeg.qformat import buffer_format, translate_buffer
from vmeg.registry import check_calls, check_definitions, check_uses, needed_externs, needed_prototypes, project_registry, statement_span
from vmeg.scanner import tokens


def default_output(path):
  name = os.path.basename(path)
  for source, result in SUFFIXES:
    if name.endswith(source):
      return name[:-len(source)] + result
  raise SystemExit("vmegc: input must end with .vmeg.c or .vmeg.cpp (or pass -o)")


def buffer_edits(text, toks):
  edits = []
  for i, (kind, value, start, _) in enumerate(toks):
    if kind != "ident" or value != "Buffer":
      continue
    if is_pointer(toks, i):
      fmt, after = buffer_format(toks, i)
      edits.append((start, toks[after - 1][3] - start, "void" if fmt == "void" else "u32"))
      continue
    if buffer_format(toks, i)[0] is None:
      edits.append((start, len("Buffer"), BUFFER_TYPE))
      continue
    first, last = statement_span(toks, i)
    begin, end = toks[first][2], toks[last][3]
    try:
      edits.append((begin, end - begin, translate_buffer(text[begin:end], BUFFER_TYPE)))
    except ValueError as e:
      raise ValueError(f"line {text.count(chr(10), 0, start) + 1}: {e}") from None
  return edits


def render(text, blocks, path):
  return translate(text, blocks, path)


def extern_edit(text, toks, blocks, quoted, declarations):
  first = min((block[1] for block in blocks), default=len(text))
  includes = [(start, end) for kind, value, start, end in toks if kind == "pp" and value.startswith("#include") and start < first]
  lines = "".join(f"\n{re.sub(r'\bBuffer\b', BUFFER_TYPE, declaration)}" for declaration in declarations)
  if not includes:
    return (0, 0, lines.lstrip("\n") + "\n" + f'#line 1 "{quoted}"\n')
  at = includes[-1][1]
  resume = text.count("\n", 0, at) + 2
  return (at, 0, f'{lines}\n#line {resume} "{quoted}"')


def indented(text, block, code):
  indent = line_indent(text, block[1])
  return "\n".join(f"{indent}{line}" for line in code.split("\n")) if code else code


def statement_code(text, block, records):
  indent = line_indent(text, block[1])
  return "\n".join(f"{indent}{call}" for record in records for call in record["calls"])


def closing_codes(text, blocks, codes):
  opened = []
  found = []
  for block, code in zip(blocks, codes):
    if block[0] == "kernel-block":
      opened.append(build_only(text, block))
    elif block[0] == "kernel-block-end" and opened.pop():
      code = ""
    found.append(code)
  return found


def directive_break(out):
  tail = ""
  while out and not out[-1].strip():
    tail = out.pop() + tail
  if out:
    kept = out[-1].rstrip(" \t\n")
    if len(kept) != len(out[-1]):
      tail = out[-1][len(kept):] + tail
      out[-1] = kept
  if not out:
    return ""
  out.append("\n\n" if tail.count("\n") >= 2 else tail)
  return "" if out[-1].endswith("\n") else "\n"


def translate(text, blocks, path, registry=None, warnings=None, compat=None, cache_file=None):
  quoted = path.replace("\\", "\\\\").replace('"', '\\"')
  toks = list(tokens(text))
  registry = registry or project_registry([(path, text)], compat=compat)
  on_process = (on_process_edit(text, toks, quoted) or (None, None))[0]
  out = [f'#line 1 "{quoted}"\n']
  check_buffers(text, toks, blocks)
  found = []
  codes = []
  staged_kernels = {call["name"] for call in registry["calls"] if call.get("has_async") or ("config" in call["actions"] and "exec" not in call["actions"])}
  cache = load_cache(cache_file) if cache_file else None
  tag = compiler_tag() if cache_file else None
  dirty = False
  try:
    for block in blocks:
      began = time.perf_counter()
      if block[0] == "kernel":
        name = kernel_name(text, block)
        staged = name in staged_kernels
        if cache is not None:
          h = kernel_hash(name, text[block[1]:block[3]], compat, staged, tag)
          entry = cache.get(name)
          if isinstance(entry, dict) and entry.get("hash") == h:
            codes.append(entry["code"])
            found.extend((line, msg) for line, msg in entry.get("warnings", []))
            print(f"vmegc: kernel {name} cached", file=sys.stderr, flush=True)
            continue
        print(f"vmegc: kernel {name} compiling...", file=sys.stderr, flush=True)
        local_found = []
        code = generate(text, block, local_found, compat, staged)
        codes.append(code)
        found.extend(local_found)
        if cache is not None:
          cache[name] = {"hash": h, "code": code, "warnings": [[line, msg] for line, msg in local_found]}
          dirty = True
        print(f"vmegc: kernel {name} transpiled ({(time.perf_counter() - began) * 1000:.0f} ms)", file=sys.stderr, flush=True)
      else:
        codes.append(generate(text, block, found, compat, False))
  finally:
    if dirty and cache_file:
      save_cache(cache_file, cache)
  records, per_block, call_params, call_memories = block_statement_records(text, blocks)
  canonical_transfer_helpers(text, blocks, registry, per_block)
  codes = [statement_code(text, block, records[block[1]]) if block[0] == "block-statement" else f"{line_indent(text, block[1])}  {code}" if block[0] == "kernel-block-end" and code else indented(text, block, code) if block[0] == "declare" else code for block, code in zip(blocks, closing_codes(text, blocks, codes))]
  check_decorators(text, blocks, registry)
  assigned = params_by_kernel(text, blocks, call_params)
  check_params(text, blocks, assigned, registry)
  memories = memories_by_kernel(text, blocks, call_memories, registry)
  check_local_sources(text, blocks, registry, path, per_block)
  calls, started = call_edits(text, blocks, quoted, {on_process[0]} if on_process else set(), registry, assigned, memories)
  edits = []
  declarations = declare_struct_types(text, blocks) + needed_externs(registry, path) + needed_prototypes(registry, path)
  if declarations:
    edits.append(extern_edit(text, toks, blocks, quoted, declarations))
  if on_process and on_process[0] not in started:
    edits.append(on_process)
  edits += buffer_edits(text, toks)
  edits += memory_edits(text, toks)
  edits += calls
  edits += definition_edits(text, blocks, quoted, registry, per_block)
  edits.sort(key=lambda edit: edit[0])
  pos = 0
  for block, code in zip(blocks, codes):
    _, start, _, end = block
    before = passthrough(text, pos, start, edits)
    indent = line_indent(text, start)
    out.append(before[:-len(indent)] if indent and before.endswith(indent) else before)
    if code:
      first = text.count("\n", 0, start) + 1
      out.append(f'{directive_break(out)}#line {first} "{quoted}"\n{code}')
    line = text.count("\n", 0, end) + 1
    closing = line_indent(text, end) if block[0] == "kernel-block-end" else ""
    out.append(f'{directive_break(out)}#line {line} "{quoted}"\n{closing}')
    pos = end
  out.append(passthrough(text, pos, len(text), edits))
  result = finish_calls("".join(out))
  if warnings is not None:
    warnings.extend((path, line, message) for line, message in found)
  return result


def main(argv=None):
  parser = argparse.ArgumentParser(prog="vmegc")
  parser.add_argument("inputs", nargs="*")
  parser.add_argument("-o", "--output")
  parser.add_argument("--list", action="store_true")
  parser.add_argument("--kernel")
  parser.add_argument("--ops", action="store_true")
  parser.add_argument("--compat", choices=["fat"])
  parser.add_argument("--no-cache", action="store_true")
  args = parser.parse_args(argv)

  if args.ops:
    if args.inputs or args.output or args.list or args.compat or args.kernel is not None:
      parser.error("--ops goes alone")
    sys.stdout.write(format_operations())
    return 0
  if args.kernel is not None and not args.list:
    parser.error("--kernel goes with --list")
  if not args.inputs:
    parser.error("the input files are required")

  if args.output and len(args.inputs) != 1:
    parser.error("-o goes with a single input file, every output is written in the current directory")

  for path in args.inputs:
    if path.endswith(".vmeg.h"):
      parser.error(f"{path}: a .vmeg.h is not a source, the buffers are declared in .vmeg.c or .vmeg.cpp files")

  found = []
  warnings = []
  for path in args.inputs:
    try:
      with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    except OSError as e:
      print(f"{path}: {e.strerror.lower()}", file=sys.stderr)
      return 1
    try:
      variant_warnings = []
      text = expand_variants(remove_unroll_marks(unroll_loops(text)), warnings=variant_warnings)
      warnings.extend((path, line, message) for line, message in variant_warnings)
      found.append((path, text, find_blocks(text)))
    except ValueError as e:
      print(f"{path}: {e}", file=sys.stderr)
      return 1

  try:
    registry = project_registry([(path, text) for path, text, _ in found], compat=args.compat)
    check_definitions(registry)
    check_uses(registry)
    check_calls(registry, warnings)
  except ValueError as e:
    print(e, file=sys.stderr)
    return 1

  if args.list:
    if args.kernel is not None:
      known = [kernel_name(text, block) for _, text, blocks in found for block in blocks if block[0] == "kernel"]
      if args.kernel not in known:
        parser.error(f"no kernel '{args.kernel}' ({', '.join(known) if known else 'there is no kernel in these files'})")
    for path, text, blocks in found:
      for kind, start, open_pos, end in blocks:
        if kind in ("kernel-block-end", "block-statement", "async-block"):
          continue
        if args.kernel is not None and not (kind == "kernel" and kernel_name(text, (kind, start, open_pos, end)) == args.kernel):
          continue
        first = text.count("\n", 0, start) + 1
        last = text.count("\n", 0, end - 1) + 1
        header = " ".join(text[start:open_pos].split())
        print(f"{path}:{first}-{last}: {header}")
        if args.kernel is not None:
          try:
            _, _, _, state = build_kernel(text, (kind, start, open_pos, end), args.compat)
          except ValueError as e:
            print(f"{path}: {e}", file=sys.stderr)
            return 1
          for line in kernel_operation_lines(state):
            print(line)
    return 0

  results = []
  named = {}
  for path, text, blocks in found:
    output = args.output or default_output(path)
    if output in named:
      print(f"{path}: the output '{output}' is already the output of {named[output]}", file=sys.stderr)
      return 1
    named[output] = path
    cpath = None if args.no_cache else cache_path(output)
    try:
      result = translate(text, blocks, path, registry, warnings, args.compat, cpath)
    except ValueError as e:
      print(f"{path}: {e}", file=sys.stderr)
      return 1
    results.append((output, result))

  for path, line, message in warnings:
    print(f"{path}: line {line}: warning: {message}", file=sys.stderr)

  for output, result in results:
    if os.path.dirname(output):
      os.makedirs(os.path.dirname(output), exist_ok=True)
    with open(output, "w", encoding="utf-8", newline="") as f:
      f.write(result)
  return 0


if __name__ == "__main__":
  sys.exit(main())
