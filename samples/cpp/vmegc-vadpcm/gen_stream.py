import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))

SAMPLE_RATE = 44100
SAMPLES_PER_BUF = 512
NUM_BUFFERS = 86
TOTAL_SAMPLES = SAMPLES_PER_BUF * NUM_BUFFERS
NUM_FRAMES = TOTAL_SAMPLES // 16
NUM_TRACKS = 24


def clamp16(v):
  return max(-32768, min(32767, v))


def make_codebook():
  pairs = [
    (0.0, 0.0),
    (0.9375, 0.0),
    (1.796875, -0.8125),
    (1.53125, -0.859375),
  ]
  book = []
  for a1, a2 in pairs:
    t0 = []
    t1 = []
    p0_prev2, p0_prev1 = 1.0, 0.0
    p1_prev2, p1_prev1 = 0.0, 1.0
    for _ in range(8):
      n0 = a1 * p0_prev1 + a2 * p0_prev2
      n1 = a1 * p1_prev1 + a2 * p1_prev2
      t0.append(clamp16(int(round(n0 * 2048.0))))
      t1.append(clamp16(int(round(n1 * 2048.0))))
      p0_prev2, p0_prev1 = p0_prev1, n0
      p1_prev2, p1_prev1 = p1_prev1, n1
    book.append((t0, t1))
  return book


def decode_half(ins, pred, last6, last7):
  t0, t1 = pred
  out = []
  for i in range(8):
    acc = (ins[i] << 11) + t0[i] * last6 + t1[i] * last7
    for j in range(i):
      acc += ins[j] * t1[i - j - 1]
    out.append(clamp16(acc >> 11))
  return out


def rmul6(a, b):
  return (a * b + 32) >> 6


def decode_half_vme_q6(ins, pred, last6, last7):
  t0, t1 = pred
  out = []
  for i in range(8):
    acc = (ins[i] << 5) + rmul6(last6, t0[i]) + rmul6(last7, t1[i])
    for j in range(i):
      acc += rmul6(ins[j], t1[i - j - 1])
    out.append(clamp16((acc + 16) >> 5))
  return out


def encode_frame(pcm16, book, last6, last7):
  best_err = 1 << 62
  best_hdr = 0
  best_nibbles = [0] * 16
  best_state = (last6, last7)

  for pidx, pred in enumerate(book):
    t0, t1 = pred
    l6, l7 = last6, last7
    raw_res = []
    for h in range(2):
      cur_ins = []
      for i in range(8):
        target = pcm16[h * 8 + i]
        pred_acc = t0[i] * l6 + t1[i] * l7
        for j in range(i):
          pred_acc += cur_ins[j] * t1[i - j - 1]
        pred_val = pred_acc >> 11
        diff = target - pred_val
        cur_ins.append(diff)
      raw_res.extend(cur_ins)
      l6, l7 = pcm16[h * 8 + 6], pcm16[h * 8 + 7]

    max_abs = max(abs(x) for x in raw_res)
    scale = 0
    while scale < 12 and max_abs > (7 << scale):
      scale += 1

    for sc in range(max(0, scale - 1), min(12, scale + 1) + 1):
      l6, l7 = last6, last7
      nibbles = []
      err = 0
      step = 1 << sc
      half_step = step >> 1
      for h in range(2):
        cur_ins = []
        for i in range(8):
          target = pcm16[h * 8 + i]
          pred_acc = t0[i] * l6 + t1[i] * l7
          for j in range(i):
            pred_acc += cur_ins[j] * t1[i - j - 1]
          pred_val = pred_acc >> 11
          diff = target - pred_val
          if diff >= 0:
            q = (diff + half_step) >> sc
          else:
            q = -((-diff + half_step) >> sc)
          if q > 7:
            q = 7
          elif q < -8:
            q = -8
          nibbles.append(q)
          cur_ins.append(q << sc)
        out = decode_half(cur_ins, pred, l6, l7)
        for i in range(8):
          d = pcm16[h * 8 + i] - out[i]
          err += d * d
        l6, l7 = out[6], out[7]
      if err < best_err:
        best_err = err
        best_hdr = (sc << 4) | pidx
        best_nibbles = nibbles
        best_state = (l6, l7)

  frame = [best_hdr]
  for i in range(0, 16, 2):
    hi = best_nibbles[i] & 0xf
    lo = best_nibbles[i + 1] & 0xf
    frame.append((hi << 4) | lo)
  return frame, best_state[0], best_state[1], best_err


def synth_voice(notes, kind, amp, seed):
  step_len = TOTAL_SAMPLES // len(notes)
  pcm = []
  ph = seed * 0.731
  two_pi = 2.0 * math.pi
  inv_sr = two_pi / float(SAMPLE_RATE)

  for i in range(TOTAL_SAMPLES):
    nidx = min(len(notes) - 1, i // step_len)
    pos = (i % step_len) / float(step_len)
    t = i / float(SAMPLE_RATE)
    freq = notes[nidx]
    if freq <= 0.0:
      pcm.append(0)
      continue

    vib = 1.0
    if kind == "lead":
      vib = 1.0 + 0.0055 * math.sin(two_pi * 5.2 * t)
    elif kind == "flute":
      vib = 1.0 + 0.0065 * min(1.0, pos * 2.5) * math.sin(two_pi * 5.8 * t)
    elif kind == "cello":
      vib = 1.0 + 0.0045 * math.sin(two_pi * 4.6 * t)
    elif kind == "violin":
      vib = 1.0 + 0.0075 * math.sin(two_pi * 6.1 * t)
    elif kind == "pad":
      vib = 1.0 + 0.0030 * math.sin(two_pi * 3.2 * t + seed)
    elif kind == "choir":
      vib = 1.0 + 0.0050 * math.sin(two_pi * 4.8 * t + seed)

    ph += freq * vib * inv_sr

    if kind == "lead":
      env = 1.0
      if pos < 0.08:
        env = 0.5 - 0.5 * math.cos(math.pi * pos / 0.08)
      elif pos > 0.78:
        env = 0.5 + 0.5 * math.cos(math.pi * (pos - 0.78) / 0.22)
      val = 0.72 * math.sin(ph) + 0.20 * math.sin(2.0 * ph) + 0.08 * math.sin(3.0 * ph)
    elif kind == "bass":
      env = 0.65 + 0.35 * math.exp(-pos * 2.2)
      if pos < 0.03:
        env *= pos / 0.03
      elif pos > 0.85:
        env *= (1.0 - pos) / 0.15
      val = (
        0.42 * math.sin(ph)
        + 0.34 * math.sin(2.0 * ph)
        + 0.16 * math.sin(3.0 * ph)
        + 0.08 * math.sin(4.0 * ph)
      )
    elif kind == "pad":
      env = 1.0
      if pos < 0.12:
        env = 0.5 - 0.5 * math.cos(math.pi * pos / 0.12)
      elif pos > 0.82:
        env = 0.5 + 0.5 * math.cos(math.pi * (pos - 0.82) / 0.18)
      swell = 0.88 + 0.12 * math.sin(two_pi * 2.5 * t + seed)
      val = swell * (
        0.50 * math.sin(ph)
        + 0.28 * math.sin(2.0 * ph)
        + 0.14 * math.sin(3.0 * ph)
        + 0.08 * math.sin(4.0 * ph)
      )
    elif kind == "pluck":
      env = math.exp(-pos * 4.8)
      if pos < 0.015:
        env *= pos / 0.015
      elif pos > 0.90:
        env *= (1.0 - pos) / 0.10
      val = 0.65 * math.sin(ph) + 0.23 * math.sin(2.0 * ph) + 0.12 * math.sin(3.0 * ph)
    elif kind == "bell":
      env = math.exp(-pos * 3.6)
      if pos < 0.01:
        env *= pos / 0.01
      elif pos > 0.90:
        env *= (1.0 - pos) / 0.10
      mod = 1.35 * math.exp(-pos * 5.0) * math.sin(2.0 * ph)
      val = 0.80 * math.sin(ph + mod) + 0.20 * math.sin(3.0 * ph)
    elif kind == "organ":
      env = 1.0
      if pos < 0.04:
        env = pos / 0.04
      elif pos > 0.86:
        env = (1.0 - pos) / 0.14
      val = (
        0.50 * math.sin(ph)
        + 0.26 * math.sin(2.0 * ph)
        + 0.14 * math.sin(3.0 * ph)
        + 0.10 * math.sin(4.0 * ph)
      )
    elif kind == "flute":
      env = 1.0
      if pos < 0.18:
        env = 0.5 - 0.5 * math.cos(math.pi * pos / 0.18)
      elif pos > 0.75:
        env = 0.5 + 0.5 * math.cos(math.pi * (pos - 0.75) / 0.25)
      val = 0.88 * math.sin(ph) + 0.09 * math.sin(3.0 * ph) + 0.03 * math.sin(2.0 * ph)
    elif kind == "brass":
      env = 1.0
      if pos < 0.24:
        env = pos / 0.24
      elif pos > 0.80:
        env = (1.0 - pos) / 0.20
      br = min(1.0, pos * 2.2)
      val = (
        0.58 * math.sin(ph)
        + 0.24 * br * math.sin(2.0 * ph)
        + 0.12 * br * math.sin(3.0 * ph)
        + 0.06 * br * math.sin(4.0 * ph)
      )
    elif kind == "marimba":
      env = math.exp(-pos * 5.5)
      if pos < 0.01:
        env *= pos / 0.01
      elif pos > 0.90:
        env *= (1.0 - pos) / 0.10
      val = 0.82 * math.sin(ph) + 0.18 * math.exp(-pos * 9.0) * math.sin(4.0 * ph)
    elif kind == "cello":
      env = 1.0
      if pos < 0.12:
        env = 0.5 - 0.5 * math.cos(math.pi * pos / 0.12)
      elif pos > 0.82:
        env = 0.5 + 0.5 * math.cos(math.pi * (pos - 0.82) / 0.18)
      val = (
        0.42 * math.sin(ph)
        + 0.28 * math.sin(2.0 * ph)
        + 0.16 * math.sin(3.0 * ph)
        + 0.09 * math.sin(4.0 * ph)
        + 0.05 * math.sin(5.0 * ph)
      )
    elif kind == "violin":
      env = 1.0
      if pos < 0.16:
        env = 0.5 - 0.5 * math.cos(math.pi * pos / 0.16)
      elif pos > 0.80:
        env = 0.5 + 0.5 * math.cos(math.pi * (pos - 0.80) / 0.20)
      val = 0.58 * math.sin(ph) + 0.25 * math.sin(2.0 * ph) + 0.12 * math.sin(3.0 * ph) + 0.05 * math.sin(4.0 * ph)
    elif kind == "epiano":
      env = math.exp(-pos * 1.8)
      if pos < 0.015:
        env *= pos / 0.015
      elif pos > 0.88:
        env *= (1.0 - pos) / 0.12
      mod = 0.85 * math.exp(-pos * 4.0) * math.sin(ph)
      val = 0.72 * math.sin(ph + mod) + 0.20 * math.sin(2.0 * ph) + 0.08 * math.sin(3.0 * ph)
    elif kind == "choir":
      env = 1.0
      if pos < 0.12:
        env = 0.5 - 0.5 * math.cos(math.pi * pos / 0.12)
      elif pos > 0.82:
        env = 0.5 + 0.5 * math.cos(math.pi * (pos - 0.82) / 0.18)
      trem = 0.88 + 0.12 * math.sin(two_pi * 4.2 * t + seed)
      val = trem * (
        0.48 * math.sin(ph)
        + 0.26 * math.sin(2.0 * ph)
        + 0.16 * math.sin(3.0 * ph)
        + 0.10 * math.sin(4.0 * ph)
      )
    else:
      env = math.exp(-pos * 4.0)
      if pos < 0.02:
        env *= pos / 0.02
      elif pos > 0.88:
        env *= (1.0 - pos) / 0.12
      val = 0.75 * math.sin(ph) + 0.25 * math.sin(2.0 * ph)

    pcm.append(clamp16(int(round(val * env * amp))))
  return pcm


def encode_stream(pcm, book):
  stream = []
  l6, l7 = 0, 0
  v6, v7 = 0, 0
  sig_pow = 0.0
  err_pow = 0.0
  vme_err_pow = 0.0
  for f in range(NUM_FRAMES):
    chunk = pcm[f * 16:(f + 1) * 16]
    sig_pow += sum(x * x for x in chunk)
    frame, l6_new, l7_new, err = encode_frame(chunk, book, l6, l7)
    hdr = frame[0]
    sc = hdr >> 4
    pidx = hdr & 0xf
    for h in range(2):
      ins = []
      for b in range(4):
        pk = frame[1 + h * 4 + b]
        hi = pk >> 4
        if hi >= 8:
          hi -= 16
        lo = pk & 0xf
        if lo >= 8:
          lo -= 16
        ins.append(hi << sc)
        ins.append(lo << sc)
      vout = decode_half_vme_q6(ins, book[pidx], v6, v7)
      v6, v7 = vout[6], vout[7]
      for i in range(8):
        dv = chunk[h * 8 + i] - vout[i]
        vme_err_pow += dv * dv
    l6, l7 = l6_new, l7_new
    err_pow += err
    stream.extend(frame)
  snr_sw = 10.0 * math.log10(sig_pow / max(1.0, err_pow))
  snr_vme = 10.0 * math.log10(sig_pow / max(1.0, vme_err_pow))
  return stream, snr_sw, snr_vme


def main():
  book = make_codebook()
  max_c = max(max(abs(x) for x in t0 + t1) for t0, t1 in book)
  print("Max codebook coeff = %d (32767 * max_c >> 6 = %d < 8388607)" % (max_c, (32767 * max_c) >> 6))

  vme_tracks = [
    ([523.25, 659.25, 783.99, 659.25, 587.33, 739.99, 880.00, 783.99], "lead", 15500.0),
    ([130.81, 130.81, 196.00, 196.00, 146.83, 146.83, 196.00, 196.00], "bass", 22000.0),
    ([261.63, 329.63, 392.00, 523.25, 392.00, 329.63, 293.66, 369.99, 440.00, 587.33, 440.00, 369.99, 246.94, 329.63, 392.00, 493.88], "pluck", 14500.0),
    ([329.63, 329.63, 392.00, 392.00, 369.99, 369.99, 392.00, 392.00], "pad", 19000.0),
    ([1046.50, 0.0, 987.77, 0.0, 1174.66, 0.0, 1318.51, 0.0], "bell", 12000.0),
    ([196.00, 246.94, 293.66, 246.94, 220.00, 261.63, 293.66, 220.00], "cello", 19500.0),
    ([783.99, 880.00, 987.77, 1046.50, 880.00, 783.99, 739.99, 783.99], "flute", 9500.0),
    ([196.00, 196.00, 246.94, 246.94, 220.00, 220.00, 246.94, 246.94], "brass", 14500.0),
    ([392.00, 523.25, 440.00, 392.00, 493.88, 392.00, 329.63, 392.00, 440.00, 587.33, 493.88, 440.00, 523.25, 493.88, 392.00, 329.63], "marimba", 14000.0),
    ([329.63, 329.63, 392.00, 392.00, 369.99, 369.99, 392.00, 392.00], "organ", 13000.0),
    ([523.25, 659.25, 783.99, 1046.50, 783.99, 659.25, 587.33, 739.99, 880.00, 1174.66, 880.00, 739.99, 493.88, 659.25, 783.99, 987.77, 783.99, 659.25, 587.33, 783.99, 987.77, 1174.66, 987.77, 783.99, 523.25, 659.25, 783.99, 1046.50, 783.99, 659.25, 523.25, 392.00], "arp", 12500.0),
    ([523.25, 523.25, 493.88, 493.88, 587.33, 587.33, 493.88, 493.88], "choir", 13500.0),
    ([146.83, 196.00, 220.00, 146.83, 164.81, 220.00, 196.00, 146.83], "bass", 22000.0),
    ([1567.98, 1318.51, 1479.98, 1567.98, 1760.00, 1479.98, 1318.51, 1567.98], "bell", 10500.0),
    ([329.63, 392.00, 523.25, 493.88, 392.00, 329.63, 369.99, 440.00, 587.33, 523.25, 440.00, 369.99, 392.00, 493.88, 587.33, 523.25], "epiano", 14500.0),
    ([392.00, 392.00, 493.88, 493.88, 440.00, 440.00, 493.88, 493.88], "organ", 12500.0),
    ([659.25, 783.99, 987.77, 880.00, 739.99, 880.00, 1174.66, 987.77], "violin", 12500.0),
    ([261.63, 261.63, 246.94, 246.94, 293.66, 293.66, 246.94, 246.94], "choir", 18500.0),
    ([261.63, 0.0, 329.63, 392.00, 0.0, 493.88, 392.00, 0.0, 293.66, 0.0, 369.99, 440.00, 0.0, 493.88, 392.00, 0.0], "marimba", 14000.0),
    ([261.63, 293.66, 329.63, 392.00, 293.66, 329.63, 369.99, 392.00], "brass", 13500.0),
    ([1046.50, 1318.51, 1567.98, 1318.51, 987.77, 1174.66, 1479.98, 1174.66, 1174.66, 1479.98, 1760.00, 1479.98, 987.77, 1318.51, 1567.98, 1318.51], "arp", 11000.0),
    ([440.00, 392.00, 329.63, 392.00, 440.00, 493.88, 440.00, 392.00], "flute", 10500.0),
    ([196.00, 261.63, 246.94, 196.00, 220.00, 293.66, 246.94, 196.00], "epiano", 18000.0),
    ([1318.51, 1567.98, 1975.53, 1567.98, 1479.98, 1760.00, 1975.53, 2093.00], "pluck", 10500.0),
  ]

  sw_tracks = [
    ([440.00, 523.25, 659.25, 587.33, 523.25, 440.00, 392.00, 440.00], "lead", 15500.0),
    ([110.00, 110.00, 164.81, 164.81, 174.61, 174.61, 130.81, 130.81], "bass", 22000.0),
    ([220.00, 261.63, 329.63, 440.00, 329.63, 261.63, 174.61, 220.00, 261.63, 349.23, 261.63, 220.00, 196.00, 246.94, 293.66, 392.00], "pluck", 14500.0),
    ([261.63, 261.63, 329.63, 329.63, 293.66, 293.66, 329.63, 329.63], "pad", 19000.0),
    ([880.00, 0.0, 1046.50, 0.0, 783.99, 0.0, 987.77, 0.0], "bell", 12000.0),
    ([164.81, 196.00, 246.94, 196.00, 174.61, 220.00, 246.94, 196.00], "cello", 19500.0),
    ([659.25, 783.99, 880.00, 783.99, 698.46, 659.25, 587.33, 659.25], "flute", 9500.0),
    ([164.81, 164.81, 196.00, 196.00, 174.61, 174.61, 164.81, 164.81], "brass", 14500.0),
    ([329.63, 440.00, 392.00, 329.63, 349.23, 293.66, 261.63, 329.63, 392.00, 493.88, 440.00, 392.00, 349.23, 329.63, 293.66, 261.63], "marimba", 14000.0),
    ([261.63, 261.63, 329.63, 329.63, 293.66, 293.66, 329.63, 329.63], "organ", 13000.0),
    ([440.00, 523.25, 659.25, 880.00, 659.25, 523.25, 349.23, 440.00, 523.25, 698.46, 523.25, 440.00, 392.00, 493.88, 587.33, 783.99, 587.33, 493.88, 329.63, 392.00, 493.88, 659.25, 493.88, 392.00, 440.00, 523.25, 659.25, 880.00, 659.25, 523.25, 440.00, 329.63], "arp", 12500.0),
    ([440.00, 440.00, 392.00, 392.00, 349.23, 349.23, 392.00, 392.00], "choir", 13500.0),
    ([130.81, 164.81, 196.00, 130.81, 146.83, 196.00, 164.81, 130.81], "bass", 22000.0),
    ([1318.51, 1174.66, 1046.50, 1318.51, 1396.91, 1174.66, 1046.50, 1318.51], "bell", 10500.0),
    ([261.63, 329.63, 440.00, 392.00, 329.63, 261.63, 293.66, 349.23, 440.00, 392.00, 349.23, 293.66, 329.63, 392.00, 493.88, 440.00], "epiano", 14500.0),
    ([329.63, 329.63, 392.00, 392.00, 349.23, 349.23, 392.00, 392.00], "organ", 12500.0),
    ([523.25, 659.25, 783.99, 698.46, 587.33, 698.46, 880.00, 783.99], "violin", 12500.0),
    ([220.00, 220.00, 196.00, 196.00, 174.61, 174.61, 196.00, 196.00], "choir", 18500.0),
    ([220.00, 0.0, 261.63, 329.63, 0.0, 392.00, 329.63, 0.0, 174.61, 0.0, 220.00, 261.63, 0.0, 349.23, 293.66, 0.0], "marimba", 14000.0),
    ([220.00, 246.94, 261.63, 329.63, 261.63, 293.66, 329.63, 293.66], "brass", 13500.0),
    ([880.00, 1046.50, 1318.51, 1046.50, 783.99, 987.77, 1174.66, 987.77, 698.46, 880.00, 1046.50, 880.00, 783.99, 987.77, 1318.51, 987.77], "arp", 11000.0),
    ([349.23, 329.63, 293.66, 329.63, 349.23, 392.00, 349.23, 329.63], "flute", 10500.0),
    ([164.81, 220.00, 196.00, 164.81, 174.61, 220.00, 196.00, 164.81], "epiano", 18000.0),
    ([1046.50, 1318.51, 1567.98, 1318.51, 1174.66, 1396.91, 1567.98, 1760.00], "pluck", 10500.0),
  ]

  vme_streams = []
  sw_streams = []
  for idx in range(NUM_TRACKS):
    n_v, k_v, a_v = vme_tracks[idx]
    n_s, k_s, a_s = sw_tracks[idx]
    sv, snr_v_sw, snr_v_q6 = encode_stream(synth_voice(n_v, k_v, a_v, idx + 1), book)
    ss, snr_s_sw, snr_s_q6 = encode_stream(synth_voice(n_s, k_s, a_s, idx + 25), book)
    vme_streams.append(sv)
    sw_streams.append(ss)
    print("Track %02d (%-7s): VME SNR=%.2f dB (VME-Q6=%.2f dB) | SW SNR=%.2f dB" % (idx, k_v, snr_v_sw, snr_v_q6, snr_s_sw))

  lines = [
    "#pragma once",
    "",
    "#include <stdint.h>",
    "",
    "#define VADPCM_PRED_COUNT %d" % len(book),
    "#define VADPCM_TRACK_COUNT %d" % NUM_TRACKS,
    "#define VADPCM_FRAME_COUNT %d" % NUM_FRAMES,
    "#define VADPCM_STREAM_BYTES %d" % len(vme_streams[0]),
    "",
    "static const int16_t vadpcmBook[VADPCM_PRED_COUNT][2][8] = {",
  ]
  for t0, t1 in book:
    lines.append("  {")
    lines.append("    { %s }," % ", ".join(str(x) for x in t0))
    lines.append("    { %s }," % ", ".join(str(x) for x in t1))
    lines.append("  },")
  lines.append("};")
  lines.append("")
  lines.append("static const uint8_t vadpcmStreamVme[VADPCM_TRACK_COUNT][VADPCM_STREAM_BYTES] __attribute__((aligned(64))) = {")
  for st in vme_streams:
    lines.append("  {")
    for i in range(0, len(st), 18):
      row = ", ".join("0x%02xu" % b for b in st[i:i + 18])
      lines.append("    %s," % row)
    lines.append("  },")
  lines.append("};")
  lines.append("")
  lines.append("static const uint8_t vadpcmStreamSw[VADPCM_TRACK_COUNT][VADPCM_STREAM_BYTES] __attribute__((aligned(64))) = {")
  for st in sw_streams:
    lines.append("  {")
    for i in range(0, len(st), 18):
      row = ", ".join("0x%02xu" % b for b in st[i:i + 18])
      lines.append("    %s," % row)
    lines.append("  },")
  lines.append("};")
  lines.append("")

  out_path = os.path.join(HERE, "vadpcm-stream.h")
  with open(out_path, "w", encoding="utf-8") as f:
    f.write("\n".join(lines))
  print("Wrote %s" % out_path)


if __name__ == "__main__":
  main()
  
