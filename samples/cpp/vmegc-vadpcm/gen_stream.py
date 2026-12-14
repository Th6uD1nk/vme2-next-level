import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))

SAMPLE_RATE = 44100
SAMPLES_PER_BUF = 512
NUM_BUFFERS = 86
TOTAL_SAMPLES = SAMPLES_PER_BUF * NUM_BUFFERS
NUM_FRAMES = TOTAL_SAMPLES // 16
NUM_TRACKS = 8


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


def synth_smooth_track(notes, harm2, amp):
  note_len = TOTAL_SAMPLES // len(notes)
  pcm = []
  phase1 = 0.0
  phase2 = 0.0
  for i in range(TOTAL_SAMPLES):
    nidx = min(len(notes) - 1, i // note_len)
    pos = (i % note_len) / float(note_len)
    freq = notes[nidx]
    env = 1.0
    if pos < 0.12:
      env = 0.5 - 0.5 * math.cos(math.pi * pos / 0.12)
    elif pos > 0.76:
      env = 0.5 + 0.5 * math.cos(math.pi * (pos - 0.76) / 0.24)
    phase1 += 2.0 * math.pi * freq / SAMPLE_RATE
    phase2 += 2.0 * math.pi * (freq * 2.0) / SAMPLE_RATE
    val = ((1.0 - harm2) * math.sin(phase1) + harm2 * math.sin(phase2)) * env * amp
    pcm.append(clamp16(int(round(val))))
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
    ([261.63, 329.63, 392.00, 523.25, 293.66, 392.00, 493.88, 587.33], 0.14, 18000.0),
    ([130.81, 130.81, 196.00, 196.00, 146.83, 146.83, 196.00, 196.00], 0.10, 17000.0),
    ([329.63, 392.00, 329.63, 392.00, 392.00, 493.88, 392.00, 493.88], 0.12, 16000.0),
    ([392.00, 392.00, 493.88, 493.88, 440.00, 440.00, 587.33, 587.33], 0.10, 15000.0),
    ([523.25, 659.25, 587.33, 523.25, 587.33, 783.99, 659.25, 587.33], 0.08, 14000.0),
    ([196.00, 261.63, 246.94, 196.00, 220.00, 293.66, 246.94, 196.00], 0.12, 15000.0),
    ([659.25, 523.25, 783.99, 659.25, 783.99, 587.33, 880.00, 783.99], 0.06, 13000.0),
    ([261.63, 261.63, 329.63, 329.63, 293.66, 293.66, 392.00, 392.00], 0.10, 15000.0),
  ]

  sw_tracks = [
    ([220.00, 261.63, 329.63, 440.00, 174.61, 220.00, 261.63, 349.23], 0.14, 18000.0),
    ([110.00, 110.00, 164.81, 164.81, 174.61, 174.61, 130.81, 130.81], 0.10, 17000.0),
    ([261.63, 329.63, 261.63, 329.63, 261.63, 349.23, 261.63, 349.23], 0.12, 16000.0),
    ([329.63, 329.63, 392.00, 392.00, 349.23, 349.23, 440.00, 440.00], 0.10, 15000.0),
    ([440.00, 523.25, 493.88, 440.00, 523.25, 659.25, 587.33, 523.25], 0.08, 14000.0),
    ([164.81, 220.00, 196.00, 164.81, 174.61, 261.63, 220.00, 174.61], 0.12, 15000.0),
    ([659.25, 523.25, 587.33, 440.00, 698.46, 523.25, 659.25, 523.25], 0.06, 13000.0),
    ([220.00, 220.00, 261.63, 261.63, 174.61, 174.61, 261.63, 261.63], 0.10, 15000.0),
  ]

  vme_streams = []
  sw_streams = []
  for idx in range(NUM_TRACKS):
    n_v, h_v, a_v = vme_tracks[idx]
    n_s, h_s, a_s = sw_tracks[idx]
    sv, snr_v_sw, snr_v_q6 = encode_stream(synth_smooth_track(n_v, h_v, a_v), book)
    ss, snr_s_sw, snr_s_q6 = encode_stream(synth_smooth_track(n_s, h_s, a_s), book)
    vme_streams.append(sv)
    sw_streams.append(ss)
    print("Track %d: VME-song SNR=%.2f dB (VME-Q6=%.2f dB) | SW-song SNR=%.2f dB" % (idx, snr_v_sw, snr_v_q6, snr_s_sw))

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
