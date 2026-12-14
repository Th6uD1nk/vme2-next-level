#include <psppower.h>
#include <pspdisplay.h>
#include <pspdebug.h>
#include <pspctrl.h>
#include <pspaudio.h>
#include <pspkernel.h>
#include <stdint.h>

#include <me-core-mapper/me-core.h>
#include <me-core-mapper/vme-lib.h>
#include <me-core-mapper/vme-fu-opcodes.h>

#include "vadpcm-stream.h"

PSP_MODULE_INFO("vme-vadpcm-audio", 0, 1, 1);
PSP_HEAP_SIZE_KB(-1024);
PSP_MAIN_THREAD_ATTR(PSP_THREAD_ATTR_VFPU | PSP_THREAD_ATTR_USER);

ME_LIB_SETUP_SIMPLE_SUSPEND_HANDLER();

#define PSP_VOLUME_MAX 0x8000
#define SAMPLES 512
#define PANS 2
#define FRAMES_PER_BUF (SAMPLES / 16)
#define HALVES_PER_BUF (FRAMES_PER_BUF * 2)
#define MAX_VOICES 24
#define MAX_BATCH (MAX_VOICES * HALVES_PER_BUF)
#define VME_CHUNK 1024
#undef ME_EDRAM_BASE
#define ME_EDRAM_BASE 0x40000000u

meLibSetSharedUncached32(64);
#define sharedBufferIndex (meLibSharedMemory[0])
#define sharedFrontBuffer (meLibSharedMemory[1])
#define sharedGenMode     (meLibSharedMemory[2])
#define sharedVoiceCount  (meLibSharedMemory[3])
#define sharedVmeUs       (meLibSharedMemory[4])
#define sharedSwUs        (meLibSharedMemory[5])
#define sharedBootMaxErr  (meLibSharedMemory[6])
#define sharedBufCount    (meLibSharedMemory[7])
#define sharedFramePos    (meLibSharedMemory[8])
#define sharedSoloMode    (meLibSharedMemory[9])
#define sharedSoloTrack   (meLibSharedMemory[10])
#define sharedSwTable     (&meLibSharedMemory[16])

static volatile u32* sharedAudioBuffer __attribute__((aligned(64))) = nullptr;
static int channel = -1;

static volatile int16_t* const edIns0 = (volatile int16_t*)(ME_EDRAM_BASE + 0x10000u);
static volatile int16_t* const edIns1 = (volatile int16_t*)(ME_EDRAM_BASE + 0x11000u);
static volatile int16_t* const edIns2 = (volatile int16_t*)(ME_EDRAM_BASE + 0x12000u);
static volatile int16_t* const edIns3 = (volatile int16_t*)(ME_EDRAM_BASE + 0x13000u);
static volatile int16_t* const edIns4 = (volatile int16_t*)(ME_EDRAM_BASE + 0x14000u);
static volatile int16_t* const edIns5 = (volatile int16_t*)(ME_EDRAM_BASE + 0x15000u);
static volatile int16_t* const edIns6 = (volatile int16_t*)(ME_EDRAM_BASE + 0x16000u);
static volatile int16_t* const edIns7 = (volatile int16_t*)(ME_EDRAM_BASE + 0x17000u);
static volatile int16_t* const edSt6  = (volatile int16_t*)(ME_EDRAM_BASE + 0x18000u);
static volatile int16_t* const edSt7  = (volatile int16_t*)(ME_EDRAM_BASE + 0x19000u);
static volatile int16_t* const edOut0 = (volatile int16_t*)(ME_EDRAM_BASE + 0x1a000u);
static volatile int16_t* const edOut1 = (volatile int16_t*)(ME_EDRAM_BASE + 0x1b000u);
static volatile int16_t* const edOut2 = (volatile int16_t*)(ME_EDRAM_BASE + 0x1c000u);
static volatile int16_t* const edOut3 = (volatile int16_t*)(ME_EDRAM_BASE + 0x1d000u);
static volatile int16_t* const edOut4 = (volatile int16_t*)(ME_EDRAM_BASE + 0x1e000u);
static volatile int16_t* const edOut5 = (volatile int16_t*)(ME_EDRAM_BASE + 0x1f000u);
static volatile int32_t* const edF6   = (volatile int32_t*)(ME_EDRAM_BASE + 0x20000u);
static volatile int32_t* const edF7   = (volatile int32_t*)(ME_EDRAM_BASE + 0x22000u);

volatile Buffer(void)* pI0;
volatile Buffer(void)* pI1;
volatile Buffer(void)* pI2;
volatile Buffer(void)* pI3;
volatile Buffer(void)* pI4;
volatile Buffer(void)* pI5;
volatile Buffer(void)* pI6;
volatile Buffer(void)* pI7;
volatile Buffer(void)* pSt6;
volatile Buffer(void)* pSt7;
volatile Buffer(void)* pF6;
volatile Buffer(void)* pF7;
volatile Buffer(void)* pO0;
volatile Buffer(void)* pO1;
volatile Buffer(void)* pO2;
volatile Buffer(void)* pO3;
volatile Buffer(void)* pO4;
volatile Buffer(void)* pO5;

.kernel vmeF6 pipeline {

  .params {

    int cnt;
    int t1_0;
    int t1_1;
    int t1_2;
    int t1_3;
    int t1_4;
    int t1_5;
  }

  Transfer(Halves) tr0 = { memory: pI0, count: 0, gap: cnt };
  Transfer(Halves) tr1 = { memory: pI1, count: 0, gap: cnt };
  Transfer(Halves) tr2 = { memory: pI2, count: 0, gap: cnt };
  Transfer(Halves) tr3 = { memory: pI3, count: 0, gap: cnt };
  Transfer(Halves) tr4 = { memory: pI4, count: 0, gap: cnt };
  Transfer(Halves) tr5 = { memory: pI5, count: 0, gap: cnt };
  Transfer(Halves) tr6 = { memory: pI6, count: 0, gap: cnt };
  Transfer trF6 = { memory: pF6, count: cnt };

  .load {

    .transfer = tr0;
    .scope = global;
    .offsets {

      .top0 = 0;
    }
  }
  .load {

    .transfer = tr1;
    .scope = global;
    .offsets {

      .top1 = 0;
    }
  }
  .load {

    .transfer = tr2;
    .scope = global;
    .offsets {

      .top2 = 0;
    }
  }
  .load {

    .transfer = tr3;
    .scope = global;
    .offsets {

      .top3 = 0;
    }
  }
  .load {

    .transfer = tr4;
    .scope = global;
    .offsets {

      .base0 = 0;
    }
  }
  .load {

    .transfer = tr5;
    .scope = global;
    .offsets {

      .base1 = 0;
    }
  }
  .load {

    .transfer = tr6;
    .scope = global;
    .offsets {

      .base2 = 0;
    }
  }

  .flow {

    .count = cnt;
    .slot = (round(top0 * t1_5) >> 6) + (round(top1 * t1_4) >> 6);
    .slot = slot + (round(top2 * t1_3) >> 6) + (round(top3 * t1_2) >> 6);
    .slot = slot + (round(base0 * t1_1) >> 6) + (round(base1 * t1_0) >> 6) + (base2 << 5);
  }

  .store {

    .transfer = trF6;
    .scope = global;
  }
}

.kernel vmeF7 pipeline {

  .params {

    int cnt;
    int t1_0;
    int t1_1;
    int t1_2;
    int t1_3;
    int t1_4;
    int t1_5;
    int t1_6;
  }

  Transfer(Halves) tr7 = { memory: pI7, count: 0, gap: cnt };
  Transfer trF7 = { memory: pF7, count: cnt };

  .load {

    .scope = spad;
    .offsets {

      .top0 = 0;
      .top1 = 0;
      .top2 = 0;
      .top3 = 0;
      .base0 = 0;
      .base1 = 0;
      .base2 = 0;
    }
  }
  .load {

    .transfer = tr7;
    .scope = global;
    .offsets {

      .base3 = 0;
    }
  }

  .flow {

    .count = cnt;
    .slot = (round(top0 * t1_6) >> 6) + (round(top1 * t1_5) >> 6);
    .slot = slot + (round(top2 * t1_4) >> 6) + (round(top3 * t1_3) >> 6);
    .slot = slot + (round(base0 * t1_2) >> 6) + (round(base1 * t1_1) >> 6);
    .slot = slot + (round(base2 * t1_0) >> 6) + (base3 << 5);
  }

  .store {

    .transfer = trF7;
    .scope = global;
  }
}

.kernel vmeRows02 pipeline {

  .params {

    int cnt;
    int t0_0;
    int t0_1;
    int t0_2;
    int t1_0;
    int t1_1;
    int t1_2;
  }

  Transfer(Halves) ts6 = { memory: pSt6, count: 0, gap: cnt };
  Transfer(Halves) ts7 = { memory: pSt7, count: 0, gap: cnt };
  Transfer(Halves) tr0 = { memory: pI0, count: 0, gap: cnt };
  Transfer(Halves) tr1 = { memory: pI1, count: 0, gap: cnt };
  Transfer(Halves) tr2 = { memory: pI2, count: 0, gap: cnt };
  Transfer(Halves) to0 = { memory: pO0, count: 0, gap: cnt };
  Transfer(Halves) to1 = { memory: pO1, count: 0, gap: cnt };
  Transfer(Halves) to2 = { memory: pO2, count: 0, gap: cnt };

  .load {

    .transfer = ts6;
    .scope = global;
    .offsets {

      .top0 = 0;
    }
  }
  .load {

    .transfer = ts7;
    .scope = global;
    .offsets {

      .top1 = 0;
    }
  }
  .load {

    .transfer = tr0;
    .scope = global;
    .offsets {

      .top2 = 0;
    }
  }
  .load {

    .transfer = tr1;
    .scope = global;
    .offsets {

      .top3 = 0;
    }
  }
  .load {

    .transfer = tr2;
    .scope = global;
    .offsets {

      .base0 = 0;
    }
  }

  .flow {

    .count = cnt;
    Slot s0 = (round(top0 * t0_0) >> 6) + (round(top1 * t1_0) >> 6) + (top2 << 5);
    Slot o0 = sat(round(s0 * 1), 16) >> 5;

    Slot s1 = (round(top0 * t0_1) >> 6) + (round(top1 * t1_1) >> 6) + (round(top2 * t1_0) >> 6) + (top3 << 5);
    Slot o1 = sat(round(s1 * 1), 16) >> 5;

    .slot = (round(top0 * t0_2) >> 6) + (round(top1 * t1_2) >> 6) + (round(top2 * t1_1) >> 6);
    Slot s2 = slot + (round(top3 * t1_0) >> 6) + (base0 << 5);
    Slot o2 = sat(round(s2 * 1), 16) >> 5;
  }

  .store {

    .from = o0;
    .transfer = to0;
    .scope = global;
  }
  .store {

    .from = o1;
    .transfer = to1;
    .scope = global;
  }
  .store {

    .from = o2;
    .transfer = to2;
    .scope = global;
  }
}

.kernel vmeRows34 pipeline {

  .params {

    int cnt;
    int t0_3;
    int t0_4;
    int t1_0;
    int t1_1;
    int t1_2;
    int t1_3;
    int t1_4;
  }

  Transfer(Halves) tr3 = { memory: pI3, count: 0, gap: cnt };
  Transfer(Halves) tr4 = { memory: pI4, count: 0, gap: cnt };
  Transfer(Halves) to3 = { memory: pO3, count: 0, gap: cnt };
  Transfer(Halves) to4 = { memory: pO4, count: 0, gap: cnt };

  .load {

    .scope = spad;
    .offsets {

      .top0 = 0;
      .top1 = 0;
      .top2 = 0;
      .top3 = 0;
      .base0 = 0;
    }
  }
  .load {

    .transfer = tr3;
    .scope = global;
    .offsets {

      .base1 = 0;
    }
  }
  .load {

    .transfer = tr4;
    .scope = global;
    .offsets {

      .base2 = 0;
    }
  }

  .flow {

    .count = cnt;
    .slot = (round(top0 * t0_3) >> 6) + (round(top1 * t1_3) >> 6) + (round(top2 * t1_2) >> 6);
    Slot s3 = slot + (round(top3 * t1_1) >> 6) + (round(base0 * t1_0) >> 6) + (base1 << 5);
    Slot o3 = sat(round(s3 * 1), 16) >> 5;

    .slot = (round(top0 * t0_4) >> 6) + (round(top1 * t1_4) >> 6) + (round(top2 * t1_3) >> 6);
    .slot = slot + (round(top3 * t1_2) >> 6) + (round(base0 * t1_1) >> 6);
    Slot s4 = slot + (round(base1 * t1_0) >> 6) + (base2 << 5);
    Slot o4 = sat(round(s4 * 1), 16) >> 5;
  }

  .store {

    .from = o3;
    .transfer = to3;
    .scope = global;
  }
  .store {

    .from = o4;
    .transfer = to4;
    .scope = global;
  }
}

.kernel vmeRow5 pipeline {

  .params {

    int cnt;
    int t0_5;
    int t1_0;
    int t1_1;
    int t1_2;
    int t1_3;
    int t1_4;
    int t1_5;
  }

  Transfer(Halves) tr5 = { memory: pI5, count: 0, gap: cnt };
  Transfer(Halves) to5 = { memory: pO5, count: 0, gap: cnt };

  .load {

    .scope = spad;
    .offsets {

      .top0 = 0;
      .top1 = 0;
      .top2 = 0;
      .top3 = 0;
      .base0 = 0;
      .base1 = 0;
      .base2 = 0;
    }
  }
  .load {

    .transfer = tr5;
    .scope = global;
    .offsets {

      .base3 = 0;
    }
  }

  .flow {

    .count = cnt;
    .slot = (round(top0 * t0_5) >> 6) + (round(top1 * t1_5) >> 6) + (round(top2 * t1_4) >> 6);
    .slot = slot + (round(top3 * t1_3) >> 6) + (round(base0 * t1_2) >> 6);
    Slot s5 = slot + (round(base1 * t1_1) >> 6) + (round(base2 * t1_0) >> 6) + (base3 << 5);
    .slot = sat(round(s5 * 1), 16) >> 5;
  }

  .store {

    .transfer = to5;
    .scope = global;
  }
}

typedef struct {
  uint32_t frameIdx;
  uint8_t track;
  int16_t st6;
  int16_t st7;
} VoiceState;

static const int32_t voiceGainQ8[MAX_VOICES + 1] = {
  220,
  220, 220, 180, 141, 116, 100, 100,  86,
   81,  74,  71,  68,  62,  59,  59,  56,
   51,  51,  50,  46,  43,  43,  42,  40
};

static const char* const trackNames[MAX_VOICES] = {
  "lead", "bass", "pluck", "pad", "bell", "cello", "flute", "brass",
  "marimba", "organ", "arp", "choir", "bass2", "bell2", "epiano", "organ2",
  "violin", "choir2", "marimb2", "brass2", "arp2", "flute2", "epiano2", "pluck2"
};

static inline void meInitCp0Count(void) {

  __asm__ volatile("mtc0 $0, $9\nsync\nmtc0 $0, $11\nsync\n");
}

static inline uint32_t readCp0Count(void) {

  uint32_t c;
  __asm__ volatile("mfc0 %0, $9" : "=r"(c));
  return c;
}

static inline int16_t clamp16(int32_t v) {

  if (v > 32767) {

    return 32767;
  }
  if (v < -32768) {

    return -32768;
  }
  return (int16_t)v;
}

static void initVoices(VoiceState voices[MAX_VOICES]) {

  for (int v = 0; v < MAX_VOICES; v++) {

    voices[v].track = (uint8_t)(v % VADPCM_TRACK_COUNT);
    voices[v].frameIdx = (uint32_t)(v / VADPCM_TRACK_COUNT) * 3u * (VADPCM_FRAME_COUNT / 8u);
    voices[v].st6 = 0;
    voices[v].st7 = 0;
  }
}

static inline int unpackFrameHalf(
  const uint8_t* const stream,
  uint32_t frameIdx,
  int half,
  int32_t ins[8]
) {

  const uint8_t* const fp = &stream[frameIdx * 9u];
  uint8_t hdr = fp[0];
  int scale = (int)(hdr >> 4);
  if (scale > 12) {

    scale = 12;
  }
  int pred = (int)(hdr & 0x0fu);
  if (pred >= VADPCM_PRED_COUNT) {

    pred = 0;
  }
  const uint8_t* const bytes = &fp[1 + half * 4];
  for (int b = 0; b < 4; b++) {

    uint8_t packed = bytes[b];
    int32_t hi = (int32_t)(int8_t)(packed & 0xf0u) >> 4;
    int32_t lo = (int32_t)(int8_t)(packed << 4) >> 4;
    ins[b * 2] = hi << scale;
    ins[b * 2 + 1] = lo << scale;
  }
  return pred;
}

static void decodeHalfSw(
  const int32_t ins[8],
  int pred,
  int16_t last6,
  int16_t last7,
  int16_t out[8]
) {

  const int16_t* const t0 = vadpcmBook[pred][0];
  const int16_t* const t1 = vadpcmBook[pred][1];
  for (int i = 0; i < 8; i++) {

    int32_t acc = (ins[i] << 11)
      + (int32_t)t0[i] * (int32_t)last6
      + (int32_t)t1[i] * (int32_t)last7;
    for (int j = 0; j < i; j++) {

      acc += ins[j] * (int32_t)t1[i - j - 1];
    }
    out[i] = clamp16(acc >> 11);
  }
}

static uint32_t decodeVoicesVme(
  const uint8_t streams[VADPCM_TRACK_COUNT][VADPCM_STREAM_BYTES],
  VoiceState voices[MAX_VOICES],
  int numVoices,
  short* const backBuffer
) {

  static uint16_t vPos[MAX_BATCH];
  static uint8_t vPred[MAX_BATCH];
  static uint16_t bktHb[MAX_BATCH];
  static int32_t mixBuf[SAMPLES];
  static uint32_t p0State[MAX_BATCH];

  uint32_t tStart = readCp0Count();

  for (int i = 0; i < SAMPLES; i++) {

    mixBuf[i] = 0;
  }

  int pCounts[VADPCM_PRED_COUNT] = { 0, 0, 0, 0 };
  uint32_t saveFrame[MAX_VOICES];
  for (int v = 0; v < numVoices; v++) {

    uint32_t f = voices[v].frameIdx;
    if (f >= VADPCM_FRAME_COUNT) {

      f = 0u;
      voices[v].frameIdx = 0u;
      voices[v].st6 = 0;
      voices[v].st7 = 0;
    }
    saveFrame[v] = f;
    const uint8_t* const st = streams[voices[v].track];
    for (int fr = 0; fr < FRAMES_PER_BUF; fr++) {

      if (f >= VADPCM_FRAME_COUNT) {

        f = 0u;
      }
      int p = (int)(st[f * 9u] & 0x0fu);
      if (p >= VADPCM_PRED_COUNT) {

        p = 0;
      }
      pCounts[p] += 2;
      f += 1u;
    }
  }

  int pStarts[VADPCM_PRED_COUNT];
  int pCur[VADPCM_PRED_COUNT];
  int runOff = 0;
  for (int p = 1; p < VADPCM_PRED_COUNT; p++) {

    pStarts[p] = runOff;
    pCur[p] = runOff;
    runOff += pCounts[p];
  }

  for (int v = 0; v < numVoices; v++) {

    uint32_t f = saveFrame[v];
    const uint8_t* const st = streams[voices[v].track];
    int mBase = v * HALVES_PER_BUF;

    for (int fr = 0; fr < FRAMES_PER_BUF; fr++) {

      if (f >= VADPCM_FRAME_COUNT) {

        f = 0u;
      }
      const uint8_t* const fp = &st[f * 9u];
      uint8_t hdr = fp[0];
      int sc = (int)(hdr >> 4);
      if (sc > 12) {

        sc = 12;
      }
      int p = (int)(hdr & 0x0fu);
      if (p >= VADPCM_PRED_COUNT) {

        p = 0;
      }

      for (int h = 0; h < 2; h++) {

        int hb = fr * 2 + h;
        int m = mBase + hb;
        const uint8_t* const bytes = &fp[1 + h * 4];
        int16_t i0 = (int16_t)(((int32_t)(int8_t)(bytes[0] & 0xf0u) >> 4) << sc);
        int16_t i1 = (int16_t)(((int32_t)(int8_t)(bytes[0] << 4) >> 4) << sc);
        int16_t i2 = (int16_t)(((int32_t)(int8_t)(bytes[1] & 0xf0u) >> 4) << sc);
        int16_t i3 = (int16_t)(((int32_t)(int8_t)(bytes[1] << 4) >> 4) << sc);
        int16_t i4 = (int16_t)(((int32_t)(int8_t)(bytes[2] & 0xf0u) >> 4) << sc);
        int16_t i5 = (int16_t)(((int32_t)(int8_t)(bytes[2] << 4) >> 4) << sc);
        int16_t i6 = (int16_t)(((int32_t)(int8_t)(bytes[3] & 0xf0u) >> 4) << sc);
        int16_t i7 = (int16_t)(((int32_t)(int8_t)(bytes[3] << 4) >> 4) << sc);

        vPred[m] = (uint8_t)p;
        if (p == 0) {

          int dst = hb * 8;
          mixBuf[dst + 0] += i0;
          mixBuf[dst + 1] += i1;
          mixBuf[dst + 2] += i2;
          mixBuf[dst + 3] += i3;
          mixBuf[dst + 4] += i4;
          mixBuf[dst + 5] += i5;
          mixBuf[dst + 6] += i6;
          mixBuf[dst + 7] += i7;
          p0State[m] = ((uint32_t)(uint16_t)i7 << 16) | (uint16_t)i6;
        }
        else {

          int pos = pCur[p];
          pCur[p] = pos + 1;
          vPos[m] = (uint16_t)pos;
          bktHb[pos] = (uint16_t)(hb * 8);
          edIns0[pos] = i0;
          edIns1[pos] = i1;
          edIns2[pos] = i2;
          edIns3[pos] = i3;
          edIns4[pos] = i4;
          edIns5[pos] = i5;
          edIns6[pos] = i6;
          edIns7[pos] = i7;
        }
      }
      f += 1u;
    }
  }
  meLibSync();

  for (int p = 1; p < VADPCM_PRED_COUNT; p++) {

    int total = pCounts[p];
    int start = pStarts[p];
    const int16_t* const t1 = vadpcmBook[p][1];
    for (int off = 0; off < total; off += VME_CHUNK) {

      int n = total - off;
      if (n > VME_CHUNK) {

        n = VME_CHUNK;
      }
      int cnt = n - 1;
      int base = start + off;
      pI0 = (volatile void*)&edIns0[base];
      pI1 = (volatile void*)&edIns1[base];
      pI2 = (volatile void*)&edIns2[base];
      pI3 = (volatile void*)&edIns3[base];
      pI4 = (volatile void*)&edIns4[base];
      pI5 = (volatile void*)&edIns5[base];
      pI6 = (volatile void*)&edIns6[base];
      pI7 = (volatile void*)&edIns7[base];
      pF6 = (volatile void*)&edF6[base];
      pF7 = (volatile void*)&edF7[base];

      @kernel vmeF6 config | exec | clear, vmeF7 config | exec | clear {

        .params = {
          cnt: cnt,
          t1_0: t1[0], t1_1: t1[1], t1_2: t1[2],
          t1_3: t1[3], t1_4: t1[4], t1_5: t1[5]
        };
        .params = {
          cnt: cnt,
          t1_0: t1[0], t1_1: t1[1], t1_2: t1[2], t1_3: t1[3],
          t1_4: t1[4], t1_5: t1[5], t1_6: t1[6]
        };
      }
    }
  }

  for (int v = 0; v < numVoices; v++) {

    uint32_t f = saveFrame[v];
    int16_t st6 = voices[v].st6;
    int16_t st7 = voices[v].st7;
    int mBase = v * HALVES_PER_BUF;

    for (int hb = 0; hb < HALVES_PER_BUF; hb++) {

      if ((hb & 1) == 0 && f >= VADPCM_FRAME_COUNT) {

        f = 0u;
        st6 = 0;
        st7 = 0;
      }
      int m = mBase + hb;
      int p = (int)vPred[m];
      if (p == 0) {

        uint32_t pk = p0State[m];
        st6 = (int16_t)(pk & 0xffffu);
        st7 = (int16_t)(pk >> 16);
      }
      else {

        int pos = (int)vPos[m];
        edSt6[pos] = st6;
        edSt7[pos] = st7;

        int32_t t0_6 = vadpcmBook[p][0][6];
        int32_t t1_6 = vadpcmBook[p][1][6];
        int32_t t0_7 = vadpcmBook[p][0][7];
        int32_t t1_7 = vadpcmBook[p][1][7];

        int32_t a6 = edF6[pos] + (((int32_t)st6 * t0_6 + 32) >> 6) + (((int32_t)st7 * t1_6 + 32) >> 6);
        int16_t o6 = clamp16((a6 + 16) >> 5);
        int32_t a7 = edF7[pos] + (((int32_t)st6 * t0_7 + 32) >> 6) + (((int32_t)st7 * t1_7 + 32) >> 6);
        int16_t o7 = clamp16((a7 + 16) >> 5);

        int dst = hb * 8;
        mixBuf[dst + 6] += o6;
        mixBuf[dst + 7] += o7;
        st6 = o6;
        st7 = o7;
      }
      if ((hb & 1) == 1) {

        f += 1u;
      }
    }
    voices[v].frameIdx = f;
    voices[v].st6 = st6;
    voices[v].st7 = st7;
  }
  meLibSync();

  for (int p = 1; p < VADPCM_PRED_COUNT; p++) {

    int total = pCounts[p];
    int start = pStarts[p];
    const int16_t* const t0 = vadpcmBook[p][0];
    const int16_t* const t1 = vadpcmBook[p][1];
    for (int off = 0; off < total; off += VME_CHUNK) {

      int n = total - off;
      if (n > VME_CHUNK) {

        n = VME_CHUNK;
      }
      int cnt = n - 1;
      int base = start + off;
      pSt6 = (volatile void*)&edSt6[base];
      pSt7 = (volatile void*)&edSt7[base];
      pI0  = (volatile void*)&edIns0[base];
      pI1  = (volatile void*)&edIns1[base];
      pI2  = (volatile void*)&edIns2[base];
      pI3  = (volatile void*)&edIns3[base];
      pI4  = (volatile void*)&edIns4[base];
      pI5  = (volatile void*)&edIns5[base];
      pO0  = (volatile void*)&edOut0[0];
      pO1  = (volatile void*)&edOut1[0];
      pO2  = (volatile void*)&edOut2[0];
      pO3  = (volatile void*)&edOut3[0];
      pO4  = (volatile void*)&edOut4[0];
      pO5  = (volatile void*)&edOut5[0];

      @kernel vmeRows02 config | exec | clear, vmeRows34 config | exec | clear, vmeRow5 config | exec | clear {

        .params = {
          cnt: cnt,
          t0_0: t0[0], t0_1: t0[1], t0_2: t0[2],
          t1_0: t1[0], t1_1: t1[1], t1_2: t1[2]
        };
        .params = {
          cnt: cnt,
          t0_3: t0[3], t0_4: t0[4],
          t1_0: t1[0], t1_1: t1[1], t1_2: t1[2], t1_3: t1[3], t1_4: t1[4]
        };
        .params = {
          cnt: cnt,
          t0_5: t0[5],
          t1_0: t1[0], t1_1: t1[1], t1_2: t1[2],
          t1_3: t1[3], t1_4: t1[4], t1_5: t1[5]
        };
      }

      for (int k = 0; k < n; k++) {

        int dst = (int)bktHb[base + k];
        mixBuf[dst + 0] += edOut0[k];
        mixBuf[dst + 1] += edOut1[k];
        mixBuf[dst + 2] += edOut2[k];
        mixBuf[dst + 3] += edOut3[k];
        mixBuf[dst + 4] += edOut4[k];
        mixBuf[dst + 5] += edOut5[k];
      }
    }
  }

  volatile uint32_t* const dst32 = (volatile uint32_t*)backBuffer;
  int32_t gain = voiceGainQ8[numVoices];
  for (int i = 0; i < SAMPLES; i++) {

    int16_t s = clamp16((mixBuf[i] * gain) >> 8);
    uint32_t u = (uint32_t)(uint16_t)s;
    dst32[i] = (u << 16) | u;
  }

  return readCp0Count() - tStart;
}

static uint32_t decodeVoicesSw(
  const uint8_t streams[VADPCM_TRACK_COUNT][VADPCM_STREAM_BYTES],
  VoiceState voices[MAX_VOICES],
  int numVoices,
  short* const backBuffer
) {

  static int32_t mixBuf[SAMPLES];
  uint32_t tStart = readCp0Count();

  for (int i = 0; i < SAMPLES; i++) {

    mixBuf[i] = 0;
  }

  for (int v = 0; v < numVoices; v++) {

    uint32_t fIdx = voices[v].frameIdx;
    int16_t st6 = voices[v].st6;
    int16_t st7 = voices[v].st7;
    const uint8_t* const st = streams[voices[v].track];

    for (int hb = 0; hb < HALVES_PER_BUF; hb++) {

      int half = hb & 1;
      if (half == 0 && fIdx >= VADPCM_FRAME_COUNT) {

        fIdx = 0u;
        st6 = 0;
        st7 = 0;
      }

      int32_t ins[8];
      int16_t out[8];
      int pred = unpackFrameHalf(st, fIdx, half, ins);
      decodeHalfSw(ins, pred, st6, st7, out);

      st6 = out[6];
      st7 = out[7];
      if (half == 1) {

        fIdx += 1u;
      }

      int dst = hb * 8;
      for (int r = 0; r < 8; r++) {

        mixBuf[dst + r] += out[r];
      }
    }

    voices[v].frameIdx = fIdx;
    voices[v].st6 = st6;
    voices[v].st7 = st7;
  }

  volatile uint32_t* const dst32 = (volatile uint32_t*)backBuffer;
  int32_t gain = voiceGainQ8[numVoices];
  for (int i = 0; i < SAMPLES; i++) {

    int16_t s = clamp16((mixBuf[i] * gain) >> 8);
    uint32_t u = (uint32_t)(uint16_t)s;
    dst32[i] = (u << 16) | u;
  }

  return readCp0Count() - tStart;
}

static void verifyAndBenchBoot(void) {

  static short vmeBuf[SAMPLES * PANS];
  static short swBuf[SAMPLES * PANS];
  VoiceState vVoices[MAX_VOICES];
  VoiceState sVoices[MAX_VOICES];

  initVoices(vVoices);
  initVoices(sVoices);
  uint32_t vCyc = decodeVoicesVme(vadpcmStreamVme, vVoices, MAX_VOICES, vmeBuf);
  uint32_t sCyc = decodeVoicesSw(vadpcmStreamVme, sVoices, MAX_VOICES, swBuf);

  uint32_t maxErr = 0u;
  for (int i = 0; i < SAMPLES * PANS; i += 2) {

    int32_t d = (int32_t)vmeBuf[i] - (int32_t)swBuf[i];
    if (d < 0) {

      d = -d;
    }
    if ((uint32_t)d > maxErr) {

      maxErr = (uint32_t)d;
    }
  }
  sharedBootMaxErr = maxErr;
  sharedVmeUs = vCyc / 166u;
  sharedSwUs = sCyc / 166u;

  for (int n = 1; n <= MAX_VOICES; n++) {

    initVoices(sVoices);
    uint32_t c = decodeVoicesSw(vadpcmStreamSw, sVoices, n, swBuf);
    sharedSwTable[n] = c / 166u;
  }
}

static void decodeBuffer(short* const backBuffer) {

  static VoiceState voices[MAX_VOICES];
  static uint32_t initialized = 0u;
  static uint32_t lastMode = 0u;
  static int lastCount = 1;
  static uint32_t lastSolo = 0u;
  static uint32_t lastTrack = 0u;

  if (!initialized) {

    initVoices(voices);
    initialized = 1u;
  }

  uint32_t mode = sharedGenMode;
  uint32_t solo = sharedSoloMode;
  uint32_t soloTrack = sharedSoloTrack % VADPCM_TRACK_COUNT;
  int numVoices = (int)sharedVoiceCount;
  if (numVoices < 1) {

    numVoices = 1;
  }
  if (numVoices > MAX_VOICES) {

    numVoices = MAX_VOICES;
  }

  if (mode != lastMode || solo != lastSolo || (!solo && numVoices != lastCount) || (solo && soloTrack != lastTrack)) {

    initVoices(voices);
    if (solo) {

      voices[0].track = (uint8_t)soloTrack;
      voices[0].frameIdx = 0u;
      voices[0].st6 = 0;
      voices[0].st7 = 0;
    }
    lastMode = mode;
    lastCount = numVoices;
    lastSolo = solo;
    lastTrack = soloTrack;
  }

  int effVoices = solo ? 1 : numVoices;

  if (mode == 0u) {

    uint32_t cyc = decodeVoicesVme(vadpcmStreamVme, voices, effVoices, backBuffer);
    sharedVmeUs = cyc / 166u;
    sharedSwUs = sharedSwTable[effVoices];
  }
  else {

    uint32_t cyc = decodeVoicesSw(vadpcmStreamSw, voices, effVoices, backBuffer);
    sharedSwUs = cyc / 166u;
  }

  sharedFramePos = voices[0].frameIdx;
  sharedBufCount += 1u;
}

void meLibOnProcess(void) {

  meInitCp0Count();
  verifyAndBenchBoot();

  short* backBuffer = nullptr;

  while (1) {

    if (sharedFrontBuffer != (u32)backBuffer) {

      if (meCoreHwMutexTryLock() >= 0) {

        backBuffer = (short*)&sharedAudioBuffer[sharedBufferIndex * SAMPLES];
        decodeBuffer(backBuffer);
        meCoreHwMutexUnlock();
      }
    }
    meLibDelayPipeline();
  }
}

static int audioRead(SceSize args, void* argp) {

  int* const meStopped = (int*)*((int*)argp);

  sharedBufferIndex = 0u;
  sharedFrontBuffer = (u32)&sharedAudioBuffer[0];

  while (!*meStopped) {

    const u32 frontBufferIndex = !(sharedBufferIndex & 1u);

    sceAudioOutputPannedBlocking(
      channel,
      PSP_VOLUME_MAX,
      PSP_VOLUME_MAX,
      (short*)sharedFrontBuffer
    );

    while (meLibCallHwMutexTryLock() < 0) {

      sceKernelDelayThread(1);
    }
    meLibCallHwMutexUnlock();

    sharedFrontBuffer = (u32)&sharedAudioBuffer[frontBufferIndex * SAMPLES];
    sharedBufferIndex = frontBufferIndex;

    sceKernelDelayThread(1);
  }
  return sceKernelExitThread(0);
}

int main(void) {

  scePowerSetClockFrequency(333, 333, 166);

  meLibGetUncached32(sharedAudioBuffer, SAMPLES * PANS);
  sharedGenMode = 0u;
  sharedVoiceCount = 1u;
  sharedVmeUs = 0u;
  sharedSwUs = 0u;
  sharedBootMaxErr = 0u;
  sharedBufCount = 0u;
  sharedFramePos = 0u;
  sharedSoloMode = 0u;
  sharedSoloTrack = 0u;

  meLibDefaultInit();

  channel = sceAudioChReserve(PSP_AUDIO_NEXT_CHANNEL, SAMPLES, 0);

  int meStopped = 0;
  int thid = sceKernelCreateThread("audio-read", audioRead, 0x18, 0x2000, PSP_THREAD_ATTR_VFPU, 0);

  if (thid >= 0) {

    int* param[1] = { &meStopped };
    sceKernelStartThread(thid, sizeof(meStopped), &param);
  }

  pspDebugScreenInit();

  uint32_t prevBtn = 0u;
  SceCtrlData ctl;
  do {

    sceCtrlPeekBufferPositive(&ctl, 1);
    uint32_t pressed = ctl.Buttons & (~prevBtn);
    prevBtn = ctl.Buttons;

    if (pressed & PSP_CTRL_TRIANGLE) {

      sharedGenMode = (sharedGenMode + 1u) % 2u;
    }
    if (pressed & PSP_CTRL_START) {

      sharedSoloMode = (sharedSoloMode + 1u) % 2u;
    }
    if (pressed & (PSP_CTRL_UP | PSP_CTRL_RTRIGGER)) {

      if (sharedSoloMode) {

        sharedSoloTrack = (sharedSoloTrack + 1u) % VADPCM_TRACK_COUNT;
      }
      else if (sharedVoiceCount < MAX_VOICES) {

        sharedVoiceCount += 1u;
      }
    }
    if (pressed & (PSP_CTRL_DOWN | PSP_CTRL_LTRIGGER)) {

      if (sharedSoloMode) {

        sharedSoloTrack = (sharedSoloTrack + VADPCM_TRACK_COUNT - 1u) % VADPCM_TRACK_COUNT;
      }
      else if (sharedVoiceCount > 1u) {

        sharedVoiceCount -= 1u;
      }
    }

    uint32_t mode = sharedGenMode;
    uint32_t solo = sharedSoloMode;
    uint32_t trk = sharedSoloTrack % VADPCM_TRACK_COUNT;
    uint32_t nv = solo ? 1u : sharedVoiceCount;
    uint32_t vUs = sharedVmeUs;
    uint32_t sUs = sharedSwUs;
    uint32_t vPct = (vUs * 100u) / 11610u;
    uint32_t sPct = (sUs * 100u) / 11610u;
    uint32_t ratio100 = (vUs > 0u) ? ((sUs * 100u) / vUs) : 0u;

    pspDebugScreenSetXY(0, 0);
    pspDebugScreenPrintf("VME VADPCM 24-Voice Streaming\n\n");
    pspDebugScreenPrintf("Active Decoder : %s\n", mode == 0u ? "[ VME+ME ]    " : "[   ME   ]    ");
    if (solo) {

      pspDebugScreenPrintf("Active Voices  : [ SOLO ] Track %2lu/%u (%-7s)  \n",
        (unsigned long)(trk + 1u), (unsigned)VADPCM_TRACK_COUNT, trackNames[trk % MAX_VOICES]);
    }
    else {

      pspDebugScreenPrintf("Active Voices  : %2lu / %u  (UP/DOWN or L/R)      \n",
        (unsigned long)nv, (unsigned)MAX_VOICES);
    }
    pspDebugScreenPrintf("Stream Pos     : frame %4lu / %u (buf %lu)   \n", (unsigned long)sharedFramePos, (unsigned)VADPCM_FRAME_COUNT, (unsigned long)sharedBufCount);
    pspDebugScreenPrintf("24v Mix Diff   : max %lu LSB vs 32-bit SW      \n\n", (unsigned long)sharedBootMaxErr);
    pspDebugScreenPrintf("Per 512-sample buffer (11610 us budget at 44.1kHz):\n");
    pspDebugScreenPrintf("%s VME (%2lu v)  : %5lu us (%3lu%% budget) %s\n",
      mode == 0u ? ">" : " ", (unsigned long)nv, (unsigned long)vUs, (unsigned long)vPct,
      mode == 0u ? "[LIVE]" : "[last]");
    pspDebugScreenPrintf("%s SW  (%2lu v)  : %5lu us (%3lu%% budget) %s\n\n",
      mode != 0u ? ">" : " ", (unsigned long)nv, (unsigned long)sUs, (unsigned long)sPct,
      mode != 0u ? "[LIVE]" : "[ref ]");
    pspDebugScreenPrintf("Speedup vs SW  : %lu.%02lux (%s)          \n",
      (unsigned long)(ratio100 / 100u), (unsigned long)(ratio100 % 100u),
      ratio100 >= 100u ? "VME Faster" : "ME Faster ");
    pspDebugScreenPrintf("\nTRIANGLE: VME/SW  START: Solo  UP/DN: Sel  HOME: Exit\n");

    sceDisplayWaitVblankStart();
  } while (!(ctl.Buttons & PSP_CTRL_HOME));

  meStopped = 1;
  SceUInt timeout = 500000;
  sceKernelWaitThreadEnd(thid, &timeout);
  sceKernelTerminateDeleteThread(thid);

  sceAudioChRelease(channel);
  meLibFreeUncached32(sharedAudioBuffer);
  sceKernelExitGame();

  return 0;
}
