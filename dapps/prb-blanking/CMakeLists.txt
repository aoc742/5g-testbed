# SPDX-License-Identifier: BSD-3-Clause-Clear
# Commercial Real-Time PRB Blanking OCUDU dApp (Class-B Scheduler Control)
#
# Built out-of-tree against DeepSig's OCUDU AI-RAN WG2 dApp Platform & SDK (OCUDUDapp).
# Produces:
#   1. prb_blanking_scheduler_cpu.so           (Class-B Scheduler PRB Blanking MODULE, 0x00010006)
#   2. prb_blanking_scheduler_cpu.manifest.json + .spdx.json (Hash-bound manifest + SPDX-2.3 SBOM)
#   3. prb_blanking_tests                      (Unit, ABI, E3 CAS, and Class-C -> Class-B closed-loop tests)
#   4. prb_blanking_bench                      (Real-time <100 us deadline & blanking efficiency benchmarks)

cmake_minimum_required(VERSION 3.18)
project(ocudu_dapp_prb_blanking VERSION 1.0.0 LANGUAGES CXX)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type (Release recommended for <100 us Class-B deadline)" FORCE)
endif()

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_VISIBILITY_PRESET hidden)
set(CMAKE_VISIBILITY_INLINES_HIDDEN ON)

if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
  if(CMAKE_BUILD_TYPE STREQUAL "Release")
    add_compile_options(-O3 -fno-math-errno)
    if(CMAKE_SYSTEM_PROCESSOR MATCHES "x86_64|AMD64")
      add_compile_options(-march=x86-64-v3)
    endif()
  endif()
endif()

option(PRB_BLANKING_BUILD_TESTS "Build unit tests and benchmark harness" ON)

find_package(OCUDUDapp 0.1 CONFIG REQUIRED)
include(CTest)

# Locate OCUDU SDK manifest generator script
set(OCUDU_DAPP_MANIFEST_SCRIPT "" CACHE FILEPATH "Path to write_package_manifest.cmake")
if(NOT OCUDU_DAPP_MANIFEST_SCRIPT)
  foreach(_cand
      "${CMAKE_CURRENT_SOURCE_DIR}/../../src/ocudu-dapp-sdk/cmake/write_package_manifest.cmake"
      "${OCUDUDapp_DIR}/write_package_manifest.cmake"
      "/opt/ocudu/share/ocudu/dapp/cmake/write_package_manifest.cmake")
    if(EXISTS "${_cand}")
      set(OCUDU_DAPP_MANIFEST_SCRIPT "${_cand}")
      break()
    endif()
  endforeach()
endif()

# Core PRB Blanking static library (shared by MODULE, tests, and benchmarks)
add_library(prb_blanking_core STATIC
  src/prb_blanking_engine.cpp
)
set_target_properties(prb_blanking_core PROPERTIES
  POSITION_INDEPENDENT_CODE ON
  CXX_VISIBILITY_PRESET default)
target_include_directories(prb_blanking_core PUBLIC
  ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(prb_blanking_core PUBLIC
  OCUDUDapp::reference_scheduler_algorithm
  OCUDUDapp::DAppSDK)

# Class-B PRB Blanking Scheduler dApp MODULE (Interface: 0x00010006)
add_library(prb_blanking_scheduler_cpu MODULE
  src/module.cpp
  src/module_support.cpp
  src/management.cpp
)
set_target_properties(prb_blanking_scheduler_cpu PROPERTIES
  PREFIX ""
  LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/catalog
  RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/catalog)
target_include_directories(prb_blanking_scheduler_cpu PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(prb_blanking_scheduler_cpu PRIVATE
  prb_blanking_core
  OCUDUDapp::reference_support
  OCUDUDapp::DAppSDK)

# Hash-bound OCUDU Package Manifest & SPDX-2.3 SBOM
if(OCUDU_DAPP_MANIFEST_SCRIPT)
  set(_pb_manifest ${CMAKE_BINARY_DIR}/catalog/prb_blanking_scheduler_cpu.manifest.json)
  set(_pb_sbom     ${CMAKE_BINARY_DIR}/catalog/prb_blanking_scheduler_cpu.spdx.json)
  add_custom_command(
    OUTPUT ${_pb_manifest} ${_pb_sbom}
    COMMAND ${CMAKE_COMMAND}
      -DOUTPUT=${_pb_manifest}
      -DSBOM=${_pb_sbom}
      -DARTIFACT=$<TARGET_FILE:prb_blanking_scheduler_cpu>
      -DPACKAGE_ID=a94e1003-7c2b-4d8a-9f11-00000000d001
      -DGLOBAL_NAME=org.ocudu.commercial.prb-blanking.cpu
      "-DVENDOR=OCUDU Commercial AI-RAN"
      -DVERSION=1
      -DDAPP_CLASS=B
      -DINTERFACE_ID=0x00010006
      -DPACKAGE_PLACEMENT=in_process
      -DINTERFACE_PLACEMENT=in_process
      -DCAPABILITIES=0
      -DBACKEND=cpu
      -P ${OCUDU_DAPP_MANIFEST_SCRIPT}
    DEPENDS prb_blanking_scheduler_cpu ${OCUDU_DAPP_MANIFEST_SCRIPT}
    VERBATIM)
  add_custom_target(prb_blanking_scheduler_cpu_package ALL DEPENDS ${_pb_manifest} ${_pb_sbom})
endif()

if(PRB_BLANKING_BUILD_TESTS)
  add_executable(prb_blanking_tests tests/prb_blanking_tests.cpp)
  target_link_libraries(prb_blanking_tests PRIVATE
    prb_blanking_core
    OCUDUDapp::reference_support
    OCUDUDapp::DAppSDK
    dl)
  add_test(NAME unit.prb_blanking
    COMMAND prb_blanking_tests $<TARGET_FILE:prb_blanking_scheduler_cpu>)

  add_executable(prb_blanking_bench tests/prb_blanking_bench.cpp)
  target_link_libraries(prb_blanking_bench PRIVATE
    prb_blanking_core
    OCUDUDapp::DAppSDK)
endif()
