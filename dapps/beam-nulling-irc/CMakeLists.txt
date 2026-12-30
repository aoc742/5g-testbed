# SPDX-License-Identifier: BSD-3-Clause-Clear
# Commercial Real-Time Beam Nulling & Interference Cancellation OCUDU dApp Suite
#
# Built against DeepSig's OCUDU AI-RAN WG2 dApp Platform & SDK (OCUDUDapp / OCUDUDAppSDK).
# Produces:
#   1. beam_nulling_irc_cpu.so          (Class A Inline PHY Equalizer / Beam Nulling & MMSE-IRC)
#   2. fcme_spectrum_guardian_cpu.so    (Class C Observe & Advise FCME + Spatial Spectrum Guardian)
#   3. Hash-bound OCUDU package manifests (.manifest.json) + SPDX-2.3 SBOMs (.spdx.json)
#   4. beam_nulling_irc_tests           (Unit, ABI contract, numerical & edge-case tests)
#   5. beam_nulling_irc_bench           (Multi-scenario RF & real-time latency benchmark suite)

cmake_minimum_required(VERSION 3.18)
project(ocudu_dapp_beam_nulling_irc VERSION 1.0.0 LANGUAGES CXX)

if(NOT CMAKE_BUILD_TYPE AND NOT CMAKE_CONFIGURATION_TYPES)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type (Release recommended for real-time PHY)" FORCE)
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
      add_compile_options(-march=x86-64-v3) # AVX2 + FMA portable commercial x86-64 baseline
    endif()
  endif()
endif()

option(BEAM_NULLING_ENABLE_CUDA "Build CUDA Class-A kernels when nvcc is available" OFF)
option(BEAM_NULLING_BUILD_TESTS "Build unit tests and benchmark harness" ON)

find_package(OCUDUDapp 0.1 CONFIG REQUIRED)
include(CTest)

# Locate OCUDU SDK manifest generator script (shipped with ocudu-dapp-sdk).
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

# ---------------------------------------------------------------------------
# Core DSP static library (shared by Class-A module, Class-C module, tests & bench)
# ---------------------------------------------------------------------------
add_library(beam_nulling_core STATIC
  src/fcme_detector.cpp
  src/fast_mvdr_irc.cpp
  src/pusch_beam_nulling_pipeline.cpp
  src/spectrum_fcme_guardian.cpp
)
set_target_properties(beam_nulling_core PROPERTIES
  POSITION_INDEPENDENT_CODE ON
  CXX_VISIBILITY_PRESET default)
target_include_directories(beam_nulling_core PUBLIC
  ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(beam_nulling_core PUBLIC OCUDUDapp::DAppSDK)

# ---------------------------------------------------------------------------
# 1. Class-A Inline PHY Beam Nulling & MMSE-IRC dApp MODULE
#    Interface: OCUDU_DAPP_INTERFACE_EQUALIZER_V1 (0x00010004)
# ---------------------------------------------------------------------------
add_library(beam_nulling_irc_cpu MODULE
  src/module.cpp
  src/module_support.cpp
  src/management.cpp
)
set_target_properties(beam_nulling_irc_cpu PROPERTIES
  PREFIX ""
  LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/catalog
  RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/catalog)
target_include_directories(beam_nulling_irc_cpu PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(beam_nulling_irc_cpu PRIVATE
  beam_nulling_core
  OCUDUDapp::reference_support
  OCUDUDapp::DAppSDK)

# ---------------------------------------------------------------------------
# 2. Class-C FCME + Spatial Coherence Spectrum Guardian dApp MODULE
#    Interface: OCUDU_DAPP_INTERFACE_SPECTRUM_V1 (0x00010001)
# ---------------------------------------------------------------------------
add_library(fcme_spectrum_guardian_cpu MODULE
  src/spectrum_module.cpp
  src/spectrum_management.cpp
)
set_target_properties(fcme_spectrum_guardian_cpu PROPERTIES
  PREFIX ""
  LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/catalog
  RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/catalog)
target_include_directories(fcme_spectrum_guardian_cpu PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/include)
target_link_libraries(fcme_spectrum_guardian_cpu PRIVATE
  beam_nulling_core
  OCUDUDapp::reference_support
  OCUDUDapp::DAppSDK)

# ---------------------------------------------------------------------------
# Optional CUDA kernel library for GPU-resident Class-A deployments
# ---------------------------------------------------------------------------
if(BEAM_NULLING_ENABLE_CUDA)
  include(CheckLanguage)
  check_language(CUDA)
  if(CMAKE_CUDA_COMPILER)
    enable_language(CUDA)
    find_package(CUDAToolkit REQUIRED)
    add_library(beam_nulling_cuda_kernels STATIC src/beam_nulling_irc_cuda.cu)
    set_target_properties(beam_nulling_cuda_kernels PROPERTIES POSITION_INDEPENDENT_CODE ON)
    target_link_libraries(beam_nulling_cuda_kernels PUBLIC CUDA::cudart)
  else()
    message(WARNING "BEAM_NULLING_ENABLE_CUDA=ON but nvcc not found; skipping CUDA kernel build.")
  endif()
endif()

# ---------------------------------------------------------------------------
# Hash-bound OCUDU Package Manifests & SPDX-2.3 SBOMs
# ---------------------------------------------------------------------------
if(OCUDU_DAPP_MANIFEST_SCRIPT)
  set(_bn_manifest ${CMAKE_BINARY_DIR}/catalog/beam_nulling_irc_cpu.manifest.json)
  set(_bn_sbom     ${CMAKE_BINARY_DIR}/catalog/beam_nulling_irc_cpu.spdx.json)
  add_custom_command(
    OUTPUT ${_bn_manifest} ${_bn_sbom}
    COMMAND ${CMAKE_COMMAND}
      -DOUTPUT=${_bn_manifest}
      -DSBOM=${_bn_sbom}
      -DARTIFACT=$<TARGET_FILE:beam_nulling_irc_cpu>
      -DPACKAGE_ID=a94e1001-7c2b-4d8a-9f11-00000000b001
      -DGLOBAL_NAME=org.ocudu.commercial.beam-nulling-irc.cpu
      "-DVENDOR=OCUDU Commercial AI-RAN"
      -DVERSION=1
      -DDAPP_CLASS=A
      -DINTERFACE_ID=0x00010004
      -DPACKAGE_PLACEMENT=in_process
      -DINTERFACE_PLACEMENT=in_process
      -DCAPABILITIES=0
      -DBACKEND=cpu
      -DMAX_LAYERS=1
      -P ${OCUDU_DAPP_MANIFEST_SCRIPT}
    DEPENDS beam_nulling_irc_cpu ${OCUDU_DAPP_MANIFEST_SCRIPT}
    VERBATIM)
  add_custom_target(beam_nulling_irc_cpu_package ALL DEPENDS ${_bn_manifest} ${_bn_sbom})

  set(_sp_manifest ${CMAKE_BINARY_DIR}/catalog/fcme_spectrum_guardian_cpu.manifest.json)
  set(_sp_sbom     ${CMAKE_BINARY_DIR}/catalog/fcme_spectrum_guardian_cpu.spdx.json)
  add_custom_command(
    OUTPUT ${_sp_manifest} ${_sp_sbom}
    COMMAND ${CMAKE_COMMAND}
      -DOUTPUT=${_sp_manifest}
      -DSBOM=${_sp_sbom}
      -DARTIFACT=$<TARGET_FILE:fcme_spectrum_guardian_cpu>
      -DPACKAGE_ID=a94e1002-7c2b-4d8a-9f11-00000000c001
      -DGLOBAL_NAME=org.ocudu.commercial.fcme-spectrum-guardian.cpu
      "-DVENDOR=OCUDU Commercial AI-RAN"
      -DVERSION=1
      -DDAPP_CLASS=C
      -DINTERFACE_ID=0x00010001
      -DPACKAGE_PLACEMENT=in_process
      -DINTERFACE_PLACEMENT=both
      -DCAPABILITIES=7
      -DBACKEND=cpu
      -P ${OCUDU_DAPP_MANIFEST_SCRIPT}
    DEPENDS fcme_spectrum_guardian_cpu ${OCUDU_DAPP_MANIFEST_SCRIPT}
    VERBATIM)
  add_custom_target(fcme_spectrum_guardian_cpu_package ALL DEPENDS ${_sp_manifest} ${_sp_sbom})
endif()

# ---------------------------------------------------------------------------
# Unit tests & RF / Real-Time Latency Benchmark Harness
# ---------------------------------------------------------------------------
if(BEAM_NULLING_BUILD_TESTS)
  add_executable(beam_nulling_irc_tests tests/beam_nulling_irc_tests.cpp)
  target_link_libraries(beam_nulling_irc_tests PRIVATE
    beam_nulling_core
    OCUDUDapp::reference_support
    OCUDUDapp::DAppSDK
    dl)
  add_test(NAME unit.beam_nulling_irc
    COMMAND beam_nulling_irc_tests
      $<TARGET_FILE:beam_nulling_irc_cpu>
      $<TARGET_FILE:fcme_spectrum_guardian_cpu>)

  add_executable(beam_nulling_irc_bench tests/beam_nulling_irc_bench.cpp)
  target_link_libraries(beam_nulling_irc_bench PRIVATE
    beam_nulling_core
    OCUDUDapp::DAppSDK)
endif()
