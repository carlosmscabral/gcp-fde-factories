# Doc Writer Pack Delta (`packs/generic`)

1. Maintain `.factory/[<prefix>/]factory.yaml` (`invariants`, `wave_1`, `wave_0`), root `AGENTS.md` (`<= 6 KB`), and existing linked repository docs without duplicating customer ADRs.
2. Keep documentation concise, active-voice, and aligned with canonical repository terms.
3. Run `python3 /opt/gcp-fde/factory_onboard.py validate --repo .` after every documentation or `.factory/` edit to confirm zero broken links.
