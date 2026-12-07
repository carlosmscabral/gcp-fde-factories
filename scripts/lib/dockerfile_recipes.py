"""Pinned, dependency-ordered Layer 3 Dockerfile recipe renderer.

Resolves prerequisite binary dependencies topologically against an explicit allowlist
and emits digest-pinned customer Dockerfiles without mutating Layers 0 to 2.
Re-exports `validate_customer_dockerfile` from `scripts.lib.dockerfile_linter` for
backward compatibility with existing callers.
"""
from __future__ import annotations

from dataclasses import dataclass

from scripts.lib.dockerfile_linter import DIGEST_IMAGE_RE, validate_customer_dockerfile


@dataclass(frozen=True)
class BinaryRecipe:
    """Pinned container installation recipe with prerequisite binaries and smoke verification."""

    install_cmd: str
    smoke_cmd: str
    requires: tuple[str, ...] = ()
    env_lines: tuple[str, ...] = ()


INSTALL_RECIPES: dict[str, BinaryRecipe] = {
    "poetry": BinaryRecipe("pip install --no-cache-dir poetry==2.1.1", "poetry --version"),
    "ruff": BinaryRecipe("pip install --no-cache-dir ruff==0.9.9", "ruff --version"),
    "mypy": BinaryRecipe("pip install --no-cache-dir mypy==1.15.0", "mypy --version"),
    "node": BinaryRecipe(
        "(command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1) || (apt-get update && apt-get install -y --no-install-recommends nodejs npm && rm -rf /var/lib/apt/lists/*)",
        "node --version && npm --version",
    ),
    "npm": BinaryRecipe("npm --version >/dev/null", "npm --version", requires=("node",)),
    "pnpm": BinaryRecipe("npm install -g pnpm@10.6.0", "pnpm --version", requires=("node",)),
    "eslint": BinaryRecipe("npm install -g eslint@9.22.0", "eslint --version", requires=("node",)),
    "playwright": BinaryRecipe(
        "apt-get update && apt-get install -y --no-install-recommends libgl1 libegl1 libgl1-mesa-dri fonts-liberation && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir playwright==1.65.3 && playwright install --with-deps chromium && chmod -R a+rX /opt/playwright-browsers",
        "playwright --version",
        env_lines=("ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers",),
    ),
    "playwright-node": BinaryRecipe(
        "apt-get update && apt-get install -y --no-install-recommends libgl1 libegl1 libgl1-mesa-dri fonts-liberation && rm -rf /var/lib/apt/lists/* && npm install -g @playwright/test@1.65.2 && npx playwright install --with-deps chromium && chmod -R a+rX /opt/playwright-browsers",
        "npx playwright --version",
        requires=("node",),
        env_lines=("ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright-browsers",),
    ),
    "playwright-cli": BinaryRecipe(
        "npm install -g @playwright/cli@0.1.25",
        "playwright-cli --version",
        requires=("playwright-node",),
    ),
    "go": BinaryRecipe(
        "apt-get update && apt-get install -y --no-install-recommends golang-go && rm -rf /var/lib/apt/lists/*",
        "go version",
    ),
    "jdk": BinaryRecipe(
        "apt-get update && apt-get install -y --no-install-recommends default-jdk-headless && rm -rf /var/lib/apt/lists/*",
        "java -version",
    ),
    "mvn": BinaryRecipe(
        "apt-get update && apt-get install -y --no-install-recommends maven && rm -rf /var/lib/apt/lists/*",
        "mvn --version",
        requires=("jdk",),
    ),
}


def resolve_recipe_order(binaries: list[str]) -> list[str]:
    """Validates binary names against INSTALL_RECIPES and returns topologically sorted names."""
    ordered: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        if name in visiting:
            raise ValueError(f"Circular recipe dependency detected involving '{name}'.")
        if name not in INSTALL_RECIPES:
            raise ValueError(
                f"Unsupported binary '{name}' in Dockerfile recipe allowlist. Allowed: {sorted(INSTALL_RECIPES)}."
            )
        visiting.add(name)
        for dep in INSTALL_RECIPES[name].requires:
            visit(dep)
        visiting.remove(name)
        visited.add(name)
        ordered.append(name)

    for raw in binaries:
        if raw:
            visit(raw)
    return ordered


def render_conditional_dockerfile(
    pack_image_ref: str,
    missing_binaries: list[str],
    tester_only: bool = False,
    allow_local_stage_ref: bool = False,
) -> str | None:
    """Renders a digest-pinned Layer 3 derived Dockerfile when missing_binaries is non-empty.

    Emits ARG BASE_IMAGE=<pinned-digest> paired with FROM ${BASE_IMAGE} so Stage 03 can
    inject alternate or chained harness digests via --build-arg BASE_IMAGE without losing
    digest verification.
    """
    ordered = resolve_recipe_order(missing_binaries)
    if not ordered:
        return None
    if not allow_local_stage_ref and not DIGEST_IMAGE_RE.match(pack_image_ref):
        raise ValueError(
            f"Base image reference '{pack_image_ref}' must be digest-pinned (<registry>/<image>@sha256:<64-hex>)."
        )

    role_note = "test-engineer and qa-tester roles only" if tester_only else "project default harnesses"
    env_lines: list[str] = []
    install_lines: list[str] = []
    smoke_checks: list[str] = []
    for name in ordered:
        recipe = INSTALL_RECIPES[name]
        for env_line in recipe.env_lines:
            if env_line not in env_lines:
                env_lines.append(env_line)
        install_lines.append(f"RUN {recipe.install_cmd}")
        smoke_checks.append(recipe.smoke_cmd)

    # Always use ARG BASE_IMAGE + FROM ${BASE_IMAGE} so Stage 03 can chain tester images onto core images cleanly.
    from_block = (
        [f"FROM {pack_image_ref}"]
        if allow_local_stage_ref
        else [f"ARG BASE_IMAGE={pack_image_ref}", "FROM ${BASE_IMAGE}"]
    )
    lines = [
        f"# Conditional Layer 3 derived customer image ({role_note}).",
        "# Inherits digest-pinned pack/harness base without modifying Layers 0-2.",
        *from_block,
        "",
        "USER root",
        *env_lines,
        *install_lines,
        "",
        "# Return to unprivileged Scion runtime user (UID 1000) and verify every added binary.",
        "USER scion",
        f"RUN {' && '.join(smoke_checks)}",
        "",
    ]
    return "\n".join(lines)


__all__ = [
    "BinaryRecipe",
    "DIGEST_IMAGE_RE",
    "INSTALL_RECIPES",
    "render_conditional_dockerfile",
    "resolve_recipe_order",
    "validate_customer_dockerfile",
]
