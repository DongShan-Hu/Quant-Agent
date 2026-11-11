from quant_orchestrator.research.game_industry_state import (
    IndustryStateProtocol,
    build_industry_dataset,
    deployment_gate,
    evaluate,
)
from quant_orchestrator.research.game_panel_factor import build_panel


def test_industry_dataset_excludes_target_from_public_basket():
    protocol = IndustryStateProtocol(bootstrap_samples=50)
    dataset = build_industry_dataset(build_panel(protocol))

    assert dataset["peer_count"].eq(9).all()
    assert len(dataset) >= 95


def test_industry_state_walk_forward_has_strict_oos_rows():
    protocol = IndustryStateProtocol(bootstrap_samples=50)
    dataset = build_industry_dataset(build_panel(protocol))
    report, predictions, _, _ = evaluate(dataset, protocol)

    assert report["data"]["oos_non_overlapping_periods"] >= 45
    assert predictions["train_periods"].min() >= protocol.min_public_train_periods
    assert predictions["peer_count"].eq(9).all()
    assert predictions["residual_weight"].max() < 0.5


def test_industry_state_gate_rejects_missing_robustness():
    protocol = IndustryStateProtocol(bootstrap_samples=50)
    dataset = build_industry_dataset(build_panel(protocol))
    report, _, _, _ = evaluate(dataset, protocol)
    decision = deployment_gate(report)

    assert decision["deploy"] is False
    assert "robustness_completed" in decision["failed_checks"]
