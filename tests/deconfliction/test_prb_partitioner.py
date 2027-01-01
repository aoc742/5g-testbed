"""Unit tests for orthogonal PRB grid partitioning across NR bandwidths and network counts."""

from __future__ import annotations

import pytest

from services.network_deconfliction.prb_partitioner import (
    compress_prb_ranges,
    compute_all_partitions,
    compute_orthogonal_prb_partition,
    format_prb_ranges,
)


def test_51_prb_two_network_exact_partition_contract() -> None:
    """For 51 PRBs (20 MHz n78), 2 networks, guard=0: [0..25] and [26..50]."""
    p0 = compute_orthogonal_prb_partition(nof_prbs=51, num_networks=2, partition_index=0, guard_prbs=0)
    p1 = compute_orthogonal_prb_partition(nof_prbs=51, num_networks=2, partition_index=1, guard_prbs=0)

    assert p0.allowed_prbs == tuple(range(0, 26))
    assert p0.masked_prbs == tuple(range(26, 51))
    assert p0.allowed_ranges == ((0, 25),)
    assert p0.masked_ranges == ((26, 50),)
    assert p0.masked_ranges_str() == "26-50"

    assert p1.allowed_prbs == tuple(range(26, 51))
    assert p1.masked_prbs == tuple(range(0, 26))
    assert p1.allowed_ranges == ((26, 50),)
    assert p1.masked_ranges == ((0, 25),)
    assert p1.masked_ranges_str() == "0-25"

    assert set(p0.allowed_prbs).isdisjoint(set(p1.allowed_prbs))
    assert set(p0.allowed_prbs) | set(p1.allowed_prbs) == set(range(51))


@pytest.mark.parametrize("nof_prbs", [25, 51, 106, 273])
@pytest.mark.parametrize("num_networks", [2, 3, 4])
@pytest.mark.parametrize("guard_prbs", [0, 2])
def test_pairwise_orthogonality_and_complement_invariants(
    nof_prbs: int, num_networks: int, guard_prbs: int
) -> None:
    """Allowed PRBs are pairwise disjoint and each mask is the exact complement in [0, nof_prbs)."""
    plans = compute_all_partitions(nof_prbs=nof_prbs, num_networks=num_networks, guard_prbs=guard_prbs)
    assert len(plans) == num_networks

    full_grid = set(range(nof_prbs))
    seen: set[int] = set()
    for i, plan in enumerate(plans):
        allowed = set(plan.allowed_prbs)
        masked = set(plan.masked_prbs)
        assert len(allowed) >= 1
        assert allowed.isdisjoint(masked)
        assert allowed | masked == full_grid
        assert seen.isdisjoint(allowed)
        seen |= allowed

        # Verify guard gap between adjacent partitions
        if i > 0:
            prev_end = plans[i - 1].allowed_prbs[-1]
            cur_start = plan.allowed_prbs[0]
            assert cur_start - prev_end - 1 == guard_prbs

    expected_used = nof_prbs - guard_prbs * (num_networks - 1)
    assert len(seen) == expected_used


def test_weighted_partitioning_preserves_orthogonality_and_proportionality() -> None:
    """Weighted allocation gives higher-weight networks proportionally more PRBs while staying disjoint."""
    plans = compute_all_partitions(nof_prbs=106, num_networks=3, guard_prbs=1, weights=[3.0, 2.0, 1.0])
    sizes = [len(p.allowed_prbs) for p in plans]
    assert sum(sizes) == 106 - 2
    assert sizes[0] > sizes[1] > sizes[2] >= 1
    for i in range(len(plans)):
        for j in range(i + 1, len(plans)):
            assert set(plans[i].allowed_prbs).isdisjoint(set(plans[j].allowed_prbs))


def test_range_compression_and_validation_errors() -> None:
    """Range compression formats contiguous & singleton PRBs; invalid args raise ValueError."""
    ranges = compress_prb_ranges([0, 1, 2, 5, 10, 11, 12])
    assert ranges == ((0, 2), (5, 5), (10, 12))
    assert format_prb_ranges(ranges) == "0-2,5,10-12"
    assert compress_prb_ranges([]) == ()

    with pytest.raises(ValueError):
        compute_orthogonal_prb_partition(nof_prbs=51, num_networks=1, partition_index=0)
    with pytest.raises(ValueError):
        compute_orthogonal_prb_partition(nof_prbs=51, num_networks=2, partition_index=2)
    with pytest.raises(ValueError):
        compute_orthogonal_prb_partition(nof_prbs=6, num_networks=3, partition_index=0, guard_prbs=2)
    with pytest.raises(ValueError):
        compute_orthogonal_prb_partition(nof_prbs=51, num_networks=2, partition_index=0, weights=[1.0, 0.0])
