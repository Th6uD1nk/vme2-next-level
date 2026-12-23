import bisect
import re

DIRECTIVE_RE = re.compile(r'^[ \t]*#[ \t]*line[ \t]+(\d+)(?:[ \t]+"((?:[^"\\\n]|\\.)*)")?', re.M)


def unquote(name):
  return re.sub(r"\\(.)", r"\1", name)


def line_origins(text, path):
  marks = []
  name = path
  for match in DIRECTIVE_RE.finditer(text):
    if match.group(2) is not None:
      name = unquote(match.group(2))
    marks.append((text.count("\n", 0, match.start()) + 1, name, int(match.group(1))))
  starts = [mark[0] for mark in marks]

  def origin(line):
    index = bisect.bisect_left(starts, line) - 1
    if index < 0:
      return path, line
    at, source, first = marks[index]
    return source, first + line - at - 1

  return origin
