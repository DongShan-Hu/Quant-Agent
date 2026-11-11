from quant_orchestrator.research.game_panel_factor import (
    TARGET,
    UNIVERSE,
    PanelProtocol,
    build_panel,
    correction_weight,
    deployment_gate,
    evaluate,
)


def test_universe_is_frozen_top_ten_and_contains_target():
    assert len(UNIVERSE) == 10
    assert TARGET in UNIVERSE


def test_target_correction_is_strongly_shrunk():
    assert correction_weight(52, 104) == 1 / 3
    assert correction_weight(104, 104) == 1 / 2


def test_panel_walk_forward_uses_peers_and_target_history():
    protocol = PanelProtocol(bootstrap_samples=50)
    panel = build_panel(protocol)
    report, predictions, _, _ = evaluate(panel, protocol)
    assert report["data"]["oos_non_overlapping_periods"] >= 45
    assert predictions["common_train_rows"].min() >= protocol.min_common_train_rows
    assert predictions["target_train_periods"].min() >= protocol.min_target_train_periods
    assert predictions["correction_weight"].max() < 0.5


def test_deployment_gate_rejects_incomplete_robustness():
    protocol = PanelProtocol(bootstrap_samples=50)
    panel = build_panel(protocol)
    report, _, _, _ = evaluate(panel, protocol)
    decision = deployment_gate(report)

    assert decision["deploy"] is False
    assert decision["verdict"] == "reject"
    assert "robustness_completed" in decision["failed_checks"]
