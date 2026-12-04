// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import starlightLinksValidator from 'starlight-links-validator';

const ghRepo = process.env.GITHUB_REPOSITORY || 'carlosmscabral/gcp-fde-factories';
const [ghOwner, ghName] = ghRepo.split('/');
const site = process.env.DOCS_SITE_URL || `https://${ghOwner}.github.io`;
const base = process.env.DOCS_BASE_PATH || `/${ghName}`;
const repoUrl = process.env.DOCS_REPO_URL || `https://github.com/${ghRepo}`;
const ogImage = `${site.replace(/\/$/, '')}${base.replace(/\/$/, '')}/assets/gcp_landing_zone_and_split_sa.png`;

// Astro + Starlight configuration modeled on GoogleCloudPlatform/scion docs-site.
export default defineConfig({
  site,
  base,
  integrations: [
    starlight({
      title: 'gcp-fde-factories',
      description:
        'Guia didático visual (0 → 100) do Google Cloud Scion v0.4.0-preview.5 e da plataforma gcp-fde-factories.',
      defaultLocale: 'root',
      locales: {
        root: {
          label: 'Português (BR)',
          lang: 'pt-BR',
        },
      },
      favicon: '/favicon.svg',
      customCss: ['./src/styles/custom.css'],
      plugins: [
        starlightLinksValidator({
          exclude: [`${base.replace(/\/$/, '')}/interactive/**`],
        }),
      ],
      social: [
        {
          icon: 'github',
          label: 'GitHub',
          href: repoUrl,
        },
      ],
      editLink: {
        baseUrl: `${repoUrl}/edit/main/docs-site/`,
      },
      head: [
        { tag: 'meta', attrs: { property: 'og:image', content: ogImage } },
        { tag: 'meta', attrs: { name: 'twitter:card', content: 'summary_large_image' } },
        { tag: 'meta', attrs: { name: 'twitter:image', content: ogImage } },
        {
          tag: 'script',
          attrs: { type: 'module' },
          content: `
            const blocks = document.querySelectorAll('pre[data-language="mermaid"]');
            if (blocks.length > 0) {
              import('https://cdn.jsdelivr.net/npm/mermaid@11.6.0/dist/mermaid.esm.min.mjs')
                .then(({ default: mermaid }) => {
                  mermaid.initialize({
                    startOnLoad: false,
                    theme: 'default',
                    securityLevel: 'strict',
                    flowchart: { nodeSpacing: 55, rankSpacing: 60 },
                  });
                  blocks.forEach(async (pre, idx) => {
                    const codeEl = pre.querySelector('code');
                    const lines = codeEl ? Array.from(codeEl.querySelectorAll('.ec-line')).map((l) => l.textContent ?? '') : [];
                    const src = (lines.length ? lines.join('\\n') : pre.textContent ?? '').trim();
                    if (!src) return;
                    const wrap = document.createElement('div');
                    wrap.className = 'mermaid-card';
                    try {
                      const { svg } = await mermaid.render('mmd-svg-' + idx, src);
                      wrap.innerHTML = svg;
                      const ecWrapper = pre.closest('.expressive-code');
                      if (ecWrapper) {
                        // Preserve Expressive Code stylesheet/script tags injected in the first block on the page.
                        ecWrapper.querySelectorAll('link[rel="stylesheet"], script').forEach((asset) => {
                          document.head.appendChild(asset);
                        });
                        ecWrapper.replaceWith(wrap);
                      } else {
                        pre.replaceWith(wrap);
                      }
                    } catch (err) {
                      console.warn('Mermaid render fallback:', err);
                    }
                  });
                })
                .catch(() => {});
            }
          `,
        },
      ],
      sidebar: [
        {
          label: 'Bloco I · Visão Geral & Ciclo de Vida',
          items: [
            { label: 'O Que É o Scion & Nossa Plataforma', slug: 'fundamentos/o-que-e-scion' },
            { label: 'Linha do Tempo & Tipos de Hub', slug: 'fundamentos/ciclo-de-vida' },
          ],
        },
        {
          label: 'Bloco II · Scion: Ponteiros & Deltas FDE',
          items: [
            { label: 'Mapa Rápido do Scion & Deltas FDE', slug: 'scion/mapa-e-deltas' },
          ],
        },
        {
          label: 'Bloco III · Segurança & Identidade GCP',
          items: [
            { label: '4 Eixos, Zero-Key & Split-SA', slug: 'seguranca/modelo-de-seguranca' },
          ],
        },
        {
          label: 'Bloco IV · Usando gcp-fde-factories',
          items: [
            { label: 'Setup via AI Coding Agent (/grill-me)', slug: 'plataforma/onboarding-ai-agent' },
            { label: 'Conceitos, Packs & Fluxo SEP', slug: 'plataforma/conceitos-e-packs' },
            { label: 'Motor Kaizen & Unit Economics por PR', slug: 'plataforma/kaizen-na-pratica' },
            { label: 'Operação & Triage Dia 2', slug: 'plataforma/operacao-e-triage' },
          ],
        },
        {
          label: 'Guias Operacionais (PT-BR)',
          items: [
            { label: 'Hands-On Walkthrough (Zero → $0)', slug: 'guias/hands-on-walkthrough' },
            { label: 'Landing Zone & Org Policies', slug: 'guias/landing-zone-requirements' },
          ],
        },
        {
          label: 'Governance, Specs & Reference (EN)',
          items: [
            { label: 'Platform Hub Setup (1 Hub → N)', slug: 'guias/platform-hub-setup' },
            { label: 'Enterprise Prerequisites', slug: 'guias/enterprise-prerequisites' },
            { label: 'Architectural Invariants', slug: 'guias/invariantes' },
            { label: 'Hillclimbing Charter', slug: 'guias/hillclimbing-charter' },
            { label: 'Qualification Status (S1–S6)', slug: 'guias/qualification-status' },
            { label: 'Upgrades & Maintenance', slug: 'guias/upgrade-and-maintenance' },
            { label: 'ADR Index (12 Active ADRs)', slug: 'guias/adrs' },
          ],
        },
        {
          label: 'Referência & Dashboards',
          items: [
            { label: 'Glossário, Prefixos & Ledger Q-*', slug: 'referencia/glossario-e-prefixos' },
            { label: 'ADRs, Invariantes & Dashboards', slug: 'referencia/guias-e-adrs' },
          ],
        },
      ],
    }),
  ],
});
