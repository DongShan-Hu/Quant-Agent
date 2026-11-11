from quant_orchestrator.research.game_panel_factor import build_panel
from quant_orchestrator.research.game_relative_value import (
    RelativeValueProtocol,
    build_relative_panel,
    deployment_gate,
    evaluate,
)


def test_relative_panel_uses_nine_public_peers():
    protocol = RelativeValueProtocol(bootstrap_samples=50)
    relative_panel = build_relative_panel(build_panel(protocol))
    target = relative_panel.xs("002555", level="symbol")

    assert target["peer_count"].eq(9).all()
    assert len(relative_panel) >= 950


def test_relative_value_walk_forward_is_strictly_oos():
    protocol = RelativeValueProtocol(bootstrap_samples=50)
    relative_panel = build_relative_panel(build_panel(protocol))
    report, predictions, _, _ = evaluate(relative_panel, protocol)

    assert report["data"]["oos_non_overlapping_periods"] >= 45
    assert predictions["public_train_rows"].min() >= protocol.min_public_train_rows
    assert predictions["target_train_periods"].min() >= protocol.min_target_train_periods
    assert predictions["peer_count"].eq(9).all()


def test_relative_value_gate_rejects_missing_robustness():
    protocol = RelativeValueProtocol(bootstrap_samples=50)
    relative_panel = build_relative_panel(build_panel(protocol))
    report, _, _, _ = evaluate(relative_panel, protocol)
    decision = deployment_gate(report)

    assert decision["deploy"] is False
    assert "robustness_completed" in decision["failed_checks"]
