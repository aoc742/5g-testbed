FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

# Install OCUDU C++20 build dependencies, ZeroMQ, SCTP, and interactive debugging tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    ca-certificates \
    ccache \
    clang \
    clang-format \
    clang-tidy \
    cmake \
    curl \
    gdb \
    git \
    iproute2 \
    iputils-ping \
    libboost-program-options-dev \
    libconfig++-dev \
    libfftw3-dev \
    libgtest-dev \
    libmbedtls-dev \
    libsctp-dev \
    libyaml-cpp-dev \
    libzmq3-dev \
    lksctp-tools \
    make \
    ninja-build \
    pkg-config \
    python3 \
    tcpdump \
    tmux \
    vim \
    && rm -rf /var/lib/apt/lists/*

ENV PATH="/usr/lib/ccache:${PATH}"

WORKDIR /workspace/ocudu

COPY build-and-run.sh /usr/local/bin/ocudu-dev
RUN sed -i 's/\r$//' /usr/local/bin/ocudu-dev && chmod +x /usr/local/bin/ocudu-dev

ENTRYPOINT ["/usr/local/bin/ocudu-dev"]
