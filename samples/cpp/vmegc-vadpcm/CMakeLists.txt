cmake_minimum_required(VERSION 3.11)
set(CMAKE_TOOLCHAIN_FILE "$ENV{PSPDEV}/psp/share/pspdev.cmake" CACHE PATH "toolchain file")
project(vadpcm-audio-shared C CXX ASM)

set(VMEGC_COMPAT "fat" CACHE STRING "" FORCE)
include(../../../cmake/vmegc.cmake)

add_executable(vadpcm-audio-shared)
vmegc_sources(vadpcm-audio-shared SOURCES main.vmeg.cpp)
target_include_directories(vadpcm-audio-shared PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})

target_compile_options(vadpcm-audio-shared PRIVATE
  -Os
  -G0
  -Wall
  -fno-pic
  $<$<COMPILE_LANGUAGE:CXX>:-std=c++11>
  $<$<COMPILE_LANGUAGE:CXX>:-fno-rtti>
  $<$<COMPILE_LANGUAGE:CXX>:-fno-exceptions>
)

target_link_libraries(vadpcm-audio-shared
  nl-me-core
  nl-me-core-lib
  nl-vme-lib
  psppower
  pspge
  pspdisplay
  pspctrl
  pspdebug
  pspaudio
)

create_pbp_file(TARGET vadpcm-audio-shared TITLE "VME VADPCM Audio" BUILD_PRX)
