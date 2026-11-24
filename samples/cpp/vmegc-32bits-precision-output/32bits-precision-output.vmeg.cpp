#include <pspctrl.h>
#include <pspdisplay.h>
#include <pspkernel.h>
#include <psppower.h>
#include <me-core-mapper/me-core.h>
#include <me-core-mapper/vme-fu-opcodes.h>

PSP_MODULE_INFO("vme-acc-32", 0, 1, 1);
PSP_HEAP_SIZE_KB(-1024);
PSP_MAIN_THREAD_ATTR(PSP_THREAD_ATTR_VFPU | PSP_THREAD_ATTR_USER);
ME_LIB_SETUP_SIMPLE_SUSPEND_HANDLER();
meLibSetSharedUncached32(10);
#define meCounter (meLibSharedMemory[1])

volatile Buffer back[16] = { 0x012345, 0xFDCBAA, 0xFCBA99, 0x045678, 0x056789, 0x06789A, 0xF87655, 0xF76544, 0x09ABCD, 0xF54322, 0x0BCDEF, 0xF32110, 0xF210FF, 0x0EF012, 0x0F0123, 0xEFFDCC };
volatile Buffer front[16] = { 0x000007, 0xFFFFF4, 0x000005, 0xFFFFEC, 0xFFFFF1, 0x000003, 0x000012, 0xFFFFF7, 0xFFFFFC, 0x000011, 0x00000B, 0xFFFFFA, 0x00000E, 0x000008, 0xFFFFFE, 0xFFFFED };
volatile Buffer sharedRes[16] = { 0 };

.kernel mac32Split direct {

  Transfer in[2] = { { memory: front, count: 15 }, { memory: back, count: 15 } };
  for i in 0..1 {

    .load {

      .transfer = in[i];
      .scope = global;
      .offsets {

        top[i] = 0;
      }
    }
  }
  Staging s0;
  .pe0 {

    .top = { count: 15 };
    .write = { count: 30, step: 2, cyc: auto };
    s0 = mac(top0, top1);
    .spad = s0 & 0xffff;
  }
  .pe1 {

    .top = { count: 15 };
    .write = { count: 30, step: 2, offset: 1, cyc: auto };
    .spad = sat(mac(top0, top1), 16) >> 16;
  }
}
.kernel mac32Merge direct {

  Transfer(Halves) tr = { memory: sharedRes, count: 0, gap: 31 };
  .pe0 {

    .base = { count: 31 };
  }
  .pe1 {

    .base = { count: 31 };
  }
  .pe2 {

    .write = { count: 31, cyc: auto };
    .spad = base0 | base1;
  }
  .store {

    .transfer = tr;
    .scope = global;
    .offsets {

      .base2 = 0;
    }
  }
}
void meLibOnProcess(void) {

  @emulate "mac32" {

    @kernel mac32Split config | exec {
    }
    @kernel mac32Merge config | exec {
    }
  }
  while (1) {

    meCounter += 1;
  }
}

void displayData(void) {

  const u32* const out = (u32*)(0x40000000 | (u32)sharedRes);
  pspDebugScreenSetXY(1, 2);
  pspDebugScreenPrintf("VME Output Vectors:");
  for (int row = 0; row < 4; ++row) {

    const int i = row * 4;
    pspDebugScreenSetXY(1, 3 + row);
    pspDebugScreenPrintf("%08lx, %08lx, %08lx, %08lx", out[i], out[i + 1], out[i + 2], out[i + 3]);
  }
}

int main() {

  meLibDefaultInit();
  pspDebugScreenInit();
  SceCtrlData ctl;
  do {

    sceCtrlPeekBufferPositive(&ctl, 1);
    pspDebugScreenSetXY(1, 0);
    pspDebugScreenPrintf("ME Counter: 0x%08lx", meCounter);
    displayData();
    sceDisplayWaitVblank();
  } while (!(ctl.Buttons & PSP_CTRL_HOME));
  sceKernelDelayThread(100000);
  sceKernelExitGame();
  return 0;
}
