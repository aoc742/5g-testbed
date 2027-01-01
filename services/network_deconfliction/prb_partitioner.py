"""Orthogonal PRB grid partitioner for co-located 5G NR cells (Tier-2 ICIC)."""

from __future__ import annotations

from typing import Optional, Sequence

from .models import PrbPartitionPlan


def compress_prb_ranges(prbs: Sequence[int]) -> tuple[tuple[int, int], ...]:
    """Compress a sorted or unsorted sequence of PRB indices into inclusive (start, end) ranges."""
    if not prbs:
        return ()
    ordered = sorted(set(int(p) for p in prbs))
    ranges: list[tuple[int, int]] = []
    start = ordered[0]
    prev = ordered[0]
    for p in ordered[1:]:
        if p == prev + 1:
            prev = p
        else:
            ranges.append((start, prev))
            start = p
            prev = p
    ranges.append((start, prev))
    return tuple(ranges)


def format_prb_ranges(ranges: Sequence[tuple[int, int]]) -> str:
    """Format inclusive (start, end) ranges into comma-separated string (e.g., '0-25,30-50')."""
    parts: list[str] = []
    for start, end in ranges:
        parts.append(f"{start}-{end}" if start != end else str(start))
    return ",".join(parts)


def _allocate_sizes(
    usable_prbs: int,
    num_networks: int,
    weights: Optional[Sequence[float]] = None,
) -> list[int]:
    """Compute strictly positive integer PRB counts summing exactly to usable_prbs."""
    if weights is None:
        base, rem = divmod(usable_prbs, num_networks)
        return [base + (1 if i < rem else 0) for i in range(num_networks)]

    if len(weights) != num_networks:
        raise ValueError(
            f"weights length ({len(weights)}) must match num_networks ({num_networks})"
        )
    w_floats = [float(w) for w in weights]
    if any(w <= 0.0 for w in w_floats):
        raise ValueError("All partition weights must be strictly positive")

    # Guarantee at least 1 PRB per network, then apportion remaining PRBs via largest remainder.
    total_w = sum(w_floats)
    remaining = usable_prbs - num_networks
    exact_extra = [remaining * (w / total_w) for w in w_floats]
    floors = [int(x) for x in exact_extra]
    leftover = remaining - sum(floors)
    remainders = sorted(
        range(num_networks),
        key=lambda i: (-(exact_extra[i] - floors[i]), i),
    )
    sizes = [1 + floors[i] for i in range(num_networks)]
    for i in remainders[:leftover]:
        sizes[i] += 1
    return sizes


def compute_orthogonal_prb_partition(
    nof_prbs: int,
    num_networks: int,
    partition_index: int,
    guard_prbs: int = 0,
    weights: Optional[Sequence[float]] = None,
) -> PrbPartitionPlan:
    """Compute strictly disjoint allowed and masked PRBs for one co-located network.

    For example, with nof_prbs=51, num_networks=2, guard_prbs=0:
      - partition_index=0 -> allowed [0..25] (26 PRBs), masked [26..50] (25 PRBs)
      - partition_index=1 -> allowed [26..50] (25 PRBs), masked [0..25] (26 PRBs)

    Pairwise intersection of allowed_prbs across all partition indices is guaranteed empty.
    """
    if nof_prbs < 2:
        raise ValueError(f"nof_prbs must be >= 2, got {nof_prbs}")
    if num_networks < 2:
        raise ValueError(f"num_networks must be >= 2, got {num_networks}")
    if not (0 <= partition_index < num_networks):
        raise ValueError(
            f"partition_index must be in [0, {num_networks - 1}], got {partition_index}"
        )
    if guard_prbs < 0:
        raise ValueError(f"guard_prbs must be >= 0, got {guard_prbs}")

    total_guards = guard_prbs * (num_networks - 1)
    usable_prbs = nof_prbs - total_guards
    if usable_prbs < num_networks:
        raise ValueError(
            f"Not enough PRBs: nof_prbs={nof_prbs}, num_networks={num_networks}, "
            f"guard_prbs={guard_prbs} leaves {usable_prbs} usable PRBs"
        )

    sizes = _allocate_sizes(usable_prbs, num_networks, weights=weights)
    offset = 0
    for idx in range(partition_index):
        offset += sizes[idx] + guard_prbs

    start_prb = offset
    end_prb = offset + sizes[partition_index] - 1
    allowed = tuple(range(start_prb, end_prb + 1))
    allowed_set = set(allowed)
    masked = tuple(p for p in range(nof_prbs) if p not in allowed_set)

    return PrbPartitionPlan(
        nof_prbs=nof_prbs,
        num_networks=num_networks,
        partition_index=partition_index,
        guard_prbs=guard_prbs,
        allowed_prbs=allowed,
        masked_prbs=masked,
        allowed_ranges=compress_prb_ranges(allowed),
        masked_ranges=compress_prb_ranges(masked),
    )


def compute_all_partitions(
    nof_prbs: int,
    num_networks: int,
    guard_prbs: int = 0,
    weights: Optional[Sequence[float]] = None,
) -> list[PrbPartitionPlan]:
    """Compute orthogonal PRB partition plans for all network indices 0..num_networks-1."""
    return [
        compute_orthogonal_prb_partition(
            nof_prbs=nof_prbs,
            num_networks=num_networks,
            partition_index=idx,
            guard_prbs=guard_prbs,
            weights=weights,
        )
        for idx in range(num_networks)
    ]
