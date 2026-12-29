# syntax=docker/dockerfile:1.7
# Commercial OCUDU AI-RAN dApp Development & Verification Toolchain
# Extends ocudu-dev:ubuntu24.04 (or Ubuntu 24.04) with DeepSig OCUDU dApp Platform/SDK dependencies.

FROM ocudu-dev:ubuntu24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    autoconf \
    automake \
    bison \
    flex \
    libtool \
    libssl-dev \
    libflatbuffers-dev \
    flatbuffers-compiler \
    libprotobuf-dev \
    protobuf-compiler \
    libboost-program-options-dev \
    libconfig++-dev \
    libfftw3-dev \
    python3-dev \
    python3-pip \
    python3-pybind11 \
    python3-numpy \
    python3-scipy \
    python3-matplotlib \
    python3-yaml \
    python3-flatbuffers \
    python3-pil \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m pip install --no-cache-dir --break-system-packages --ignore-installed \
    'asn1tools>=0.166,<1' \
    'python-pptx>=1.0.0'

WORKDIR /workspace
