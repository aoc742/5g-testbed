FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

# Install base tools, MongoDB 8.0 (official repo), and Open5GS from official PPA
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    gnupg \
    software-properties-common \
    iproute2 \
    iptables \
    iputils-ping \
    iperf3 \
    lksctp-tools \
    procps \
    tcpdump \
    && curl -fsSL https://www.mongodb.org/static/pgp/server-8.0.asc \
        | gpg --dearmor -o /usr/share/keyrings/mongodb-server-8.0.gpg \
    && echo "deb [ arch=amd64,arm64 signed-by=/usr/share/keyrings/mongodb-server-8.0.gpg ] https://repo.mongodb.org/apt/ubuntu noble/mongodb-org/8.0 multiverse" \
        > /etc/apt/sources.list.d/mongodb-org-8.0.list \
    && add-apt-repository -y ppa:open5gs/latest \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        mongodb-org \
        open5gs \
    && rm -rf /var/lib/apt/lists/*

# Ensure runtime directories exist and install official open5gs-dbctl helper script
RUN mkdir -p /var/log/open5gs /var/run/open5gs /var/lib/mongodb \
    && curl -fsSL https://raw.githubusercontent.com/open5gs/open5gs/main/misc/db/open5gs-dbctl \
        -o /usr/local/bin/open5gs-dbctl \
    && chmod +x /usr/local/bin/open5gs-dbctl

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh && chmod +x /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
