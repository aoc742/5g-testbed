FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    iproute2 \
    iptables \
    iputils-ping \
    iperf3 \
    lksctp-tools \
    openssl \
    procps \
    python3 \
    tcpdump \
    && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /usr/local/bin/aether-dn-entrypoint.sh
COPY gen-certs.sh /usr/local/bin/aether-gen-certs.sh
RUN sed -i 's/\r$//' /usr/local/bin/aether-dn-entrypoint.sh /usr/local/bin/aether-gen-certs.sh \
    && chmod +x /usr/local/bin/aether-dn-entrypoint.sh /usr/local/bin/aether-gen-certs.sh

ENTRYPOINT ["/usr/local/bin/aether-dn-entrypoint.sh"]
