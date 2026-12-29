from __future__ import annotations

import pytest

from packages.common.errors import InvalidArgumentError
from services.project.command_whitelist import validate_command, validate_commands
from services.project.config_schema import parse_project_yaml
from services.project.ignore_rules import PathRules, build_path_rules, validate_patterns

VALID_YAML = """
project:
  id: project-a
  name: 运营管理平台
  description: 企业运营管理系统
repository:
  provider: gitlab
  url: git@gitlab.company.com:frontend/project-a.git
  default_branch: develop
  protected_branches: [main, master, develop]
runtime:
  language: typescript
  framework: vue3
  package_manager: pnpm
  node_version: "20"
commands:
  install: pnpm install --frozen-lockfile
  lint: pnpm lint
  test: pnpm test
  build: pnpm build
context:
  documents:
    - README.md
    - docs/**/*.md
  code_include:
    - src/**
    - tests/**
  ignore:
    - node_modules
    - dist
    - .env
    - secrets
permissions:
  allow_read: true
  allow_write: false
  allow_merge: false
  allow_deploy: false
owners:
  maintainers: [uid_001, uid_002]
  approvers: [uid_003]
limits:
  max_task_concurrency: 3
  max_token_budget: 200000
"""


def test_valid_config_maps_to_project_columns() -> None:
    config = parse_project_yaml(VALID_YAML)

    fields = config.to_project_fields()
    assert fields["project_key"] == "project-a"
    assert fields["repo_provider"] == "gitlab"
    assert fields["default_branch"] == "develop"
    assert fields["protected_branches"] == ["main", "master", "develop"]
    assert fields["tech_stack"]["framework"] == "vue3"
    assert fields["commands"]["test"] == "pnpm test"
    assert fields["context_config"]["code_include"] == ["src/**", "tests/**"]
    assert fields["permissions"] == {
        "allow_read": True,
        "allow_write": False,
        "allow_merge": False,
        "allow_deploy": False,
    }
    assert fields["limits"]["max_token_budget"] == 200000
    assert fields["privacy_level"] == "standard"
    assert config.owner_ids() == {"maintainer": ["uid_001", "uid_002"], "approver": ["uid_003"]}


def test_invalid_yaml_is_rejected() -> None:
    with pytest.raises(InvalidArgumentError):
        parse_project_yaml("project: [unclosed")


def test_non_mapping_root_is_rejected() -> None:
    with pytest.raises(InvalidArgumentError):
        parse_project_yaml("- project-a\n")


@pytest.mark.parametrize("project_id", ["ab", "Project_A", "project a", "a" * 65])
def test_invalid_project_id_is_rejected(project_id: str) -> None:
    with pytest.raises(InvalidArgumentError) as exc:
        parse_project_yaml(VALID_YAML.replace("id: project-a", f"id: {project_id}"))
    assert exc.value.details["errors"]


def test_unknown_top_level_key_is_rejected() -> None:
    with pytest.raises(InvalidArgumentError):
        parse_project_yaml(VALID_YAML + "\nunexpected: 1\n")


def test_write_permissions_are_rejected_in_phase_one() -> None:
    with pytest.raises(InvalidArgumentError) as exc:
        parse_project_yaml(VALID_YAML.replace("allow_write: false", "allow_write: true"))
    assert "allow_write" in str(exc.value.details)


def test_repository_url_with_credentials_is_rejected() -> None:
    with pytest.raises(InvalidArgumentError):
        parse_project_yaml(
            VALID_YAML.replace(
                "git@gitlab.company.com:frontend/project-a.git",
                "https://oauth2:token@gitlab.company.com/frontend/project-a.git",
            )
        )


def test_ignore_must_not_exclude_everything() -> None:
    with pytest.raises(InvalidArgumentError):
        parse_project_yaml(VALID_YAML.replace("    - node_modules", "    - '**'"))


@pytest.mark.parametrize(
    "command",
    [
        "pnpm test; rm -rf /",
        "pnpm test && pnpm build",
        "pnpm test | tee out.log",
        "pnpm test > out.log",
        "pnpm test `whoami`",
        "pnpm test $(whoami)",
        "sh -c 'pnpm test'",
        "curl https://example.com",
        "node -e 'process.exit(1)'",
        "python -c 'import os'",
        "pnpm --prefix /etc test",
        "pnpm test ../outside",
        "NODE_ENV=prod pnpm test",
        "",
    ],
)
def test_dangerous_commands_are_rejected(command: str) -> None:
    with pytest.raises(InvalidArgumentError):
        validate_command("test", command)


def test_allowed_commands_pass() -> None:
    validate_command("test", "pnpm test --runInBand")
    validate_command("build", "npm run build")
    validate_command("install", "pnpm install --frozen-lockfile")
    assert validate_commands({"lint": "  pnpm lint  "}) == {"lint": "pnpm lint"}


def test_unknown_command_key_is_rejected() -> None:
    with pytest.raises(InvalidArgumentError) as exc:
        validate_command("deploy", "pnpm deploy")
    assert exc.value.details["key"] == "deploy"


def test_unknown_command_key_in_config_is_rejected() -> None:
    with pytest.raises(InvalidArgumentError):
        parse_project_yaml(VALID_YAML + "  deploy: pnpm deploy\n")


def test_validate_patterns_rejects_escape_and_absolute_paths() -> None:
    for pattern in ("../secrets", "/etc/passwd", "~/x", "src/../../x", "  "):
        with pytest.raises(InvalidArgumentError):
            validate_patterns([pattern], field="context.ignore")


def test_path_rules_ignore_and_sensitive() -> None:
    rules = build_path_rules(
        {
            "code_include": ["src/**", "tests/**"],
            "documents": ["README.md", "docs/**/*.md"],
            "ignore": ["generated"],
        }
    )

    assert rules.is_code_included("src/views/User.vue")
    assert rules.is_code_included("tests/unit/a.ts")
    assert not rules.is_code_included("scripts/deploy.sh")

    assert rules.is_document_included("README.md")
    assert rules.is_document_included("docs/guide/intro.md")
    assert not rules.is_document_included("src/README.md")

    # 项目自定义 ignore、默认 ignore 与敏感路径
    assert rules.is_ignored("src/generated/api.ts")
    assert rules.is_ignored("node_modules/vue/index.js")
    assert rules.is_ignored("dist/assets/app.js")
    assert rules.is_sensitive(".env")
    assert rules.is_sensitive("config/.env.production")
    assert rules.is_sensitive("deploy/id_rsa")
    assert rules.is_sensitive("certs/server.pem")
    assert not rules.is_sensitive("src/views/User.vue")

    assert rules.is_searchable("src/views/User.vue")
    assert not rules.is_searchable("src/.env")
    assert not rules.is_searchable("src/generated/api.ts")
    assert not rules.is_searchable("node_modules/vue/index.js")


def test_path_rules_without_include_allows_all_non_ignored_paths() -> None:
    rules = PathRules()
    assert rules.is_searchable("any/file.py")
    assert not rules.is_searchable("any/.env")
