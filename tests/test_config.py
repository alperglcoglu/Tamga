"""Tests of the project config model and the config loader (paths, packages, tools, search providers)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from tamga.constants import CONFIG_FILENAME
from tamga.core.config import ProjectConfig, VersionPolicy
from tamga.core.config_loader import check_config
from tamga.core.errors import ErrorCode
from tamga.core.exit_codes import ExitCode
from tamga.core.search import ProviderHealth
from tests.factories import (
    FakeTools,
    manifest,
    mcu_device,
    project_config,
    search_ok,
    search_with,
    write_package,
    write_project,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _check(
    path: Path, tools: FakeTools | None = None, health: ProviderHealth | None = None
) -> tuple[ExitCode, set[ErrorCode]]:
    t = tools or FakeTools()
    providers = search_with(health) if health is not None else search_ok
    report = check_config(path, which=t.which, run=t.run, search_providers=providers)
    return report.exit_code, {i.code for i in report.errors}


def test_valid_config(tmp_path: Path) -> None:
    code, errors = _check(write_project(tmp_path))
    assert code is ExitCode.OK
    assert errors == set()


def test_repo_example_config_is_valid() -> None:
    report = check_config(
        REPO_ROOT / CONFIG_FILENAME,
        which=FakeTools({"gcc": "13.1.0"}).which,
        run=FakeTools().run,
        search_providers=search_ok,
    )
    assert report.errors == []
    assert report.exit_code is ExitCode.OK
    assert [p.manifest.package.id for p in report.packages] == ["example_ic"]


def test_missing_required_field(tmp_path: Path) -> None:
    cfg = project_config()
    del cfg["build"]
    code, errors = _check(write_project(tmp_path, cfg))
    assert code is ExitCode.INVALID_INPUT
    assert errors == {ErrorCode.CONFIG_INVALID}


def test_wrong_enum(tmp_path: Path) -> None:
    code, _ = _check(write_project(tmp_path, project_config(profile="verbose")))
    assert code is ExitCode.INVALID_INPUT


def test_unknown_key_rejected(tmp_path: Path) -> None:
    code, _ = _check(write_project(tmp_path, project_config(colour="blue")))
    assert code is ExitCode.INVALID_INPUT


def test_nonexistent_include_dir(tmp_path: Path) -> None:
    cfg = project_config(build={"include_dirs": ["does_not_exist"]})
    report = check_config(
        write_project(tmp_path, cfg), which=FakeTools().which, run=FakeTools().run, search_providers=search_ok
    )
    assert report.exit_code is ExitCode.INVALID_INPUT
    assert any(i.location == "build.include_dirs.0" for i in report.errors)


def test_nonexistent_package_path(tmp_path: Path) -> None:
    cfg = project_config(packages=[{"path": "nope", "device": "FAKE-IC"}])
    code, errors = _check(write_project(tmp_path, cfg))
    assert code is ExitCode.INVALID_INPUT
    assert ErrorCode.PACKAGE_NOT_FOUND in errors


def test_missing_config_file(tmp_path: Path) -> None:
    code, errors = _check(tmp_path / CONFIG_FILENAME)
    assert code is ExitCode.INVALID_INPUT
    assert errors == {ErrorCode.CONFIG_INVALID}


def test_malformed_yaml(tmp_path: Path) -> None:
    path = tmp_path / CONFIG_FILENAME
    path.write_text("packages: [unclosed", encoding="utf-8")
    code, _ = _check(path)
    assert code is ExitCode.INVALID_INPUT


def test_multiple_packages_and_toolchains(tmp_path: Path) -> None:
    write_package(tmp_path / "pkgs", "fake_mcu", manifest("fake_mcu", devices=[mcu_device()]))
    cfg = project_config(
        packages=[{"path": "pkgs/fake_ic", "device": "FAKE-IC"}, {"id": "fake_mcu", "device": "FAKE-MCU"}],
        package_paths=["pkgs"],
        toolchains=[
            {"id": "host", "kind": "gcc", "role": "host", "version": ">=12,<14"},
            {"id": "target", "kind": "arm_none_eabi_gcc", "role": "target", "arch_flags": ["-mthumb"]},
        ],
    )
    tools = FakeTools({"gcc": "13.1.0", "arm-none-eabi-gcc": "12.3.1"})
    report = check_config(write_project(tmp_path, cfg), which=tools.which, run=tools.run, search_providers=search_ok)
    assert report.exit_code is ExitCode.OK, [i.render() for i in report.issues]
    assert {p.manifest.package.id for p in report.packages} == {"fake_ic", "fake_mcu"}
    assert [t.name for t in report.tools] == ["toolchain host", "toolchain target"]


def test_missing_required_toolchain_exit_3(tmp_path: Path) -> None:
    cfg = project_config(toolchains=[{"id": "t", "kind": "tiarmclang", "role": "target"}])
    code, errors = _check(write_project(tmp_path, cfg))
    assert code is ExitCode.EXTERNAL_TOOL_MISSING
    assert errors == {ErrorCode.TOOLCHAIN_MISSING}


def test_optional_toolchain_missing_is_warning(tmp_path: Path) -> None:
    cfg = project_config(
        toolchains=[
            {"id": "host", "kind": "gcc", "role": "host"},
            {"id": "t", "kind": "tiarmclang", "role": "target", "required": False},
        ]
    )
    report = check_config(
        write_project(tmp_path, cfg), which=FakeTools().which, run=FakeTools().run, search_providers=search_ok
    )
    assert report.exit_code is ExitCode.OK
    assert any(i.code is ErrorCode.TOOLCHAIN_MISSING for i in report.issues)


def test_version_policy_defaults_to_warn() -> None:
    cfg = ProjectConfig.model_validate(project_config())
    assert cfg.toolchains[0].version_policy is VersionPolicy.WARN


def test_version_mismatch_with_warn_policy_is_warning(tmp_path: Path) -> None:
    cfg = project_config(toolchains=[{"id": "host", "kind": "gcc", "role": "host", "version": ">=14"}])
    t = FakeTools()
    report = check_config(write_project(tmp_path, cfg), which=t.which, run=t.run, search_providers=search_ok)
    assert report.exit_code is ExitCode.OK
    warnings = [i for i in report.issues if i.code is ErrorCode.TOOLCHAIN_VERSION_MISMATCH]
    assert len(warnings) == 1 and "13.1.0" in warnings[0].message


def test_version_mismatch_with_block_policy_is_error(tmp_path: Path) -> None:
    tc = {"id": "host", "kind": "gcc", "role": "host", "version": ">=14", "version_policy": "block"}
    code, errors = _check(write_project(tmp_path, project_config(toolchains=[tc])))
    assert code is ExitCode.EXTERNAL_TOOL_MISSING
    assert errors == {ErrorCode.TOOLCHAIN_VERSION_MISMATCH}


def test_invalid_version_policy_rejected() -> None:
    tc = {"id": "host", "kind": "gcc", "role": "host", "version_policy": "ignore"}
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(project_config(toolchains=[tc]))


def test_enabled_analyzer_missing(tmp_path: Path) -> None:
    cfg = project_config(analysis={"analyzers": [{"kind": "cppcheck"}, {"kind": "clang_tidy", "enabled": False}]})
    code, errors = _check(write_project(tmp_path, cfg))
    assert code is ExitCode.EXTERNAL_TOOL_MISSING
    assert errors == {ErrorCode.ANALYZER_MISSING}


def test_config_error_wins_over_tool_error(tmp_path: Path) -> None:
    cfg = project_config(
        toolchains=[{"id": "t", "kind": "tiarmclang", "role": "target"}],
        packages=[{"path": "nope", "device": "X"}],
    )
    code, _ = _check(write_project(tmp_path, cfg))
    assert code is ExitCode.INVALID_INPUT


def test_unknown_device_in_package(tmp_path: Path) -> None:
    cfg = project_config(packages=[{"path": "pkgs/fake_ic", "device": "OTHER"}])
    code, errors = _check(write_project(tmp_path, cfg))
    assert code is ExitCode.INVALID_INPUT
    assert errors == {ErrorCode.DEVICE_NOT_FOUND}


def test_incompatible_package(tmp_path: Path) -> None:
    write_package(tmp_path / "pkgs", "old", manifest("old", core_range=">=0.1,<1.0"))
    cfg = project_config(packages=[{"path": "pkgs/old", "device": "FAKE-IC"}])
    code, errors = _check(write_project(tmp_path, cfg))
    assert code is ExitCode.INVALID_INPUT
    assert errors == {ErrorCode.PACKAGE_INCOMPATIBLE}


def test_invalid_package_manifest(tmp_path: Path) -> None:
    bad = manifest("bad")
    del bad["devices"]
    write_package(tmp_path / "pkgs", "bad", bad)
    code, errors = _check(write_project(tmp_path, project_config(packages=[{"path": "pkgs/bad", "device": "X"}])))
    assert code is ExitCode.INVALID_INPUT
    assert errors == {ErrorCode.PACKAGE_INVALID}


def test_package_ref_needs_exactly_one_locator() -> None:
    cfg = project_config(packages=[{"path": "a", "id": "b", "device": "X"}])
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(cfg)


def test_build_modes_are_exclusive(tmp_path: Path) -> None:
    (tmp_path / "cc.json").write_text("[]")
    cfg = project_config(build={"compile_commands": "cc.json", "include_dirs": ["inc"]})
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(cfg)
    ok = project_config(build={"compile_commands": "cc.json"})
    code, _ = _check(write_project(tmp_path, ok))
    assert code is ExitCode.OK


def test_port_signature_needs_placeholders() -> None:
    cfg = project_config()
    cfg["codegen"]["port"]["read_signature"] = "int read(void)"
    with pytest.raises(ValidationError, match="placeholders"):
        ProjectConfig.model_validate(cfg)


def test_hook_lists_disjoint_and_critical_policy_not_configurable() -> None:
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(project_config(hooks={"enabled": ["a"], "disabled": ["a"]}))
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(project_config(hooks={"critical_failure_policy": "continue"}))


def test_rules_come_from_config() -> None:
    cfg = ProjectConfig.model_validate(project_config(rules={"forbid_dynamic_alloc": True, "max_depth": 3}))
    assert cfg.rules == {"forbid_dynamic_alloc": True, "max_depth": 3}


def test_fts5_missing_reports_tool_exit(tmp_path: Path) -> None:
    health = ProviderHealth(provider_id="fts5", available=False, reason="no such module: fts5")
    code, errors = _check(write_project(tmp_path), health=health)
    assert code is ExitCode.EXTERNAL_TOOL_MISSING
    assert errors == {ErrorCode.CAPABILITY_MISSING}


def test_trigram_missing_is_warning(tmp_path: Path) -> None:
    health = ProviderHealth(provider_id="fts5", available=True, warnings=["no trigram tokenizer"])
    t = FakeTools()
    report = check_config(write_project(tmp_path), which=t.which, run=t.run, search_providers=search_with(health))
    assert report.exit_code is ExitCode.OK
    assert any(i.code is ErrorCode.CAPABILITY_MISSING for i in report.issues)


def test_unregistered_search_provider_id_is_a_config_error(tmp_path: Path) -> None:
    t = FakeTools()
    cfg = write_project(tmp_path, project_config(search={"providers": ["fts5"]}))
    report = check_config(cfg, which=t.which, run=t.run, search_providers=dict)
    assert report.exit_code is ExitCode.INVALID_INPUT
    assert [(i.code, i.location) for i in report.errors] == [(ErrorCode.CONFIG_INVALID, "search.providers.0")]
    assert "search provider 'fts5' is not registered (registered: none)" in report.errors[0].message


def test_without_providers_key_every_discovered_provider_is_checked(tmp_path: Path) -> None:
    from tests.factories import FakeSearchProvider

    cfg = project_config()
    cfg["search"] = {"default_limit": 5}
    t = FakeTools()
    two = {"alpha": FakeSearchProvider("alpha"), "beta": FakeSearchProvider("beta")}
    report = check_config(write_project(tmp_path, cfg), which=t.which, run=t.run, search_providers=lambda: two)
    assert report.exit_code is ExitCode.OK
    assert [h.provider_id for h in report.search] == ["alpha", "beta"]
    none = check_config(write_project(tmp_path, cfg), which=t.which, run=t.run, search_providers=dict)
    assert none.exit_code is ExitCode.EXTERNAL_TOOL_MISSING
    assert [(i.code, i.message) for i in none.errors] == [
        (ErrorCode.CAPABILITY_MISSING, "no search provider is installed")
    ]


@pytest.mark.parametrize("providers", [[], ["Bad Id"], ["x", "x"]])
def test_search_provider_ids_are_validated(providers: list[str]) -> None:
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(project_config(search={"providers": providers}))


def test_default_search_providers_come_from_entry_points(tmp_path: Path) -> None:
    t = FakeTools()
    report = check_config(write_project(tmp_path), which=t.which, run=t.run)
    assert [h.provider_id for h in report.search] == ["fts5"]
    assert report.search[0].available


def test_yaml_roundtrip_of_model(tmp_path: Path) -> None:
    cfg = ProjectConfig.model_validate(project_config())
    again = ProjectConfig.model_validate(yaml.safe_load(yaml.safe_dump(cfg.model_dump(mode="json"))))
    assert again == cfg
