"""Leaderless Attrition Failover Mesh, Distributed CRDT Sync, and DTN Bundle Router.

Public exports covering:
- MOB-MESH-001: Leaderless Autonomous Donor/CU-CP Election & Attrition Failover
- MOB-MESH-002: Distributed Offline Subscriber CRDT & Signed Revocation Gossip
- MOB-MESH-003: RFC 9171-inspired DTN Bundle Store-and-Forward Router
"""

from services.attrition_mesh.donor_failover import DonorFailoverController, MicroCoreActivation
from services.attrition_mesh.dtn_bundle_router import (
    DtnBundleRouter,
    DtnMetrics,
    ReceiveBundleResult,
    compute_bundle_id,
)
from services.attrition_mesh.leader_election import (
    LeaderElectionNode,
    PeerObservation,
    run_partition_election,
)
from services.attrition_mesh.mesh_node import (
    AttritionMeshCluster,
    AttritionMeshNode,
    PartitionHealReport,
)
from services.attrition_mesh.models import (
    BundlePriority,
    ContactWindow,
    CustodyAck,
    DonorState,
    DrainResult,
    DtnBundle,
    DuDescriptor,
    DuReparentAction,
    ElectionProposal,
    ElectionRole,
    ElectionVote,
    ElectionWeights,
    FailoverEvent,
    HeartbeatMessage,
    MeshConfig,
    NodeCapabilities,
    PaceTier,
    SignedRevocation,
    SplitBrainResolution,
    SubscriberProfile,
)
from services.attrition_mesh.subscriber_crdt import (
    AddElement,
    InvalidRevocationSignatureError,
    MergeReport,
    RevocationSigner,
    SubscriberCRDTStore,
    VectorClock,
)

__all__ = [
    "AddElement",
    "AttritionMeshCluster",
    "AttritionMeshNode",
    "BundlePriority",
    "ContactWindow",
    "CustodyAck",
    "DonorFailoverController",
    "DonorState",
    "DrainResult",
    "DtnBundle",
    "DtnBundleRouter",
    "DtnMetrics",
    "DuDescriptor",
    "DuReparentAction",
    "ElectionProposal",
    "ElectionRole",
    "ElectionVote",
    "ElectionWeights",
    "FailoverEvent",
    "HeartbeatMessage",
    "InvalidRevocationSignatureError",
    "LeaderElectionNode",
    "MergeReport",
    "MeshConfig",
    "MicroCoreActivation",
    "NodeCapabilities",
    "PaceTier",
    "PartitionHealReport",
    "PeerObservation",
    "ReceiveBundleResult",
    "RevocationSigner",
    "SignedRevocation",
    "SplitBrainResolution",
    "SubscriberCRDTStore",
    "SubscriberProfile",
    "VectorClock",
    "compute_bundle_id",
    "run_partition_election",
]
