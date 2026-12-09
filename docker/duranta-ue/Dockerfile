FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

# Install Duranta / OAI 5G NR UE build dependencies, ZeroMQ (oai_zmqdevif), and dev tools
RUN apt-get update && apt-get install -y --no-install-recommends \
    autoconf \
    automake \
    bison \
    build-essential \
    ca-certificates \
    ccache \
    cmake \
    curl \
    flex \
    gdb \
    git \
    iperf3 \
    iproute2 \
    iputils-ping \
    libblas-dev \
    libboost-all-dev \
    libconfig-dev \
    liblapack-dev \
    liblapacke-dev \
    libmbedtls-dev \
    libopenblas-dev \
    libreadline-dev \
    libsctp-dev \
    libsimde-dev \
    libssl-dev \
    libtool \
    libyaml-cpp-dev \
    libyaml-dev \
    libzmq3-dev \
    lksctp-tools \
    nettle-dev \
    ninja-build \
    patch \
    pkg-config \
    python3 \
    python3-pip \
    sudo \
    tcpdump \
    tmux \
    vim \
    xxd \
    zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# Build and install OAI's required asn1c fork into /opt/asn1c (exact commit from build_helper)
RUN git clone https://github.com/mouse07410/asn1c /tmp/asn1c \
    && cd /tmp/asn1c \
    && git checkout 940dd5fa9f3917913fd487b13dfddfacd0ded06e \
    && autoreconf -iv \
    && CFLAGS="-O2 -fno-strict-aliasing" ./configure --prefix=/opt/asn1c \
    && make -j"$(nproc)" \
    && make install \
    && ldconfig \
    && rm -rf /tmp/asn1c

ENV PATH="/usr/lib/ccache:${PATH}"

WORKDIR /workspace/openairinterface5g

COPY build-and-run.sh /usr/local/bin/duranta-dev
RUN sed -i 's/\r$//' /usr/local/bin/duranta-dev && chmod +x /usr/local/bin/duranta-dev

ENTRYPOINT ["/usr/local/bin/duranta-dev"]
