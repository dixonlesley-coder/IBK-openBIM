"""UPS input constants (Round 44) — dependency-free leaf.

Ported verbatim from packages/mechx_engine/lib/electrical/ups.dart.
"""
from __future__ import annotations

# VERIFY (notAnSniClause): typical online double-conversion UPS efficiency.
k_ups_efficiency: float = 0.94
kUpsEfficiency: float = k_ups_efficiency

# VERIFY (notAnSniClause): typical 10 % battery-recharge allowance on UPS input.
k_ups_recharge_allowance: float = 1.10
kUpsRechargeAllowance: float = k_ups_recharge_allowance

# Factor from a UPS-backed board's output demand to the demand its feeder carries: 1 / eta * recharge.
k_ups_input_factor: float = k_ups_recharge_allowance / k_ups_efficiency
kUpsInputFactor: float = k_ups_input_factor
