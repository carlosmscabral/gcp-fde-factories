// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import starlightLinksValidator from 'starlight-links-validator';

// Astro + Starlight configuration modeled on GoogleCloudPlatform/scion docs-site.
export default defineConfig({
  site: 'https://carlosmscabral.github.io',
  base: '/gcp-fde-factories',
  integrations: [
    starlight({
      title: 'gcp-fde-factories',
      description:
        'Guia didático visual (0 → 100) do Google Cloud Scion v0.4.0-preview.4 e da plataforma gcp-fde-factories.',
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
          exclude: ['/gcp-fde-factories/interactive/**'],
        }),
      ],
      social: [
        {
          icon: 'github',
          label: 'GitHub',
          href: 'https://github.com/carlosmscabral/gcp-fde-factories',
        },
      ],
      editLink: {
        baseUrl: 'https://github.com/carlosmscabral/gcp-fde-factories/edit/main/docs-site/',
      },
      head: [
        {
          tag: 'link',
          attrs: {
            rel: 'stylesheet',
            href: 'https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600&display=swap',
          },
        },
        {
          tag: 'script',
          attrs: { type: 'module' },
          content: `
            const blocks = document.querySelectorAll('pre[data-language="mermaid"]');
            if (blocks.length > 0) {
              import('https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs')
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
                      const figure = pre.closest('.expressive-code') || pre;
                      figure.replaceWith(wrap);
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
          label: 'Bloco II · Dominando o Scion',
          items: [
            { label: 'Arquitetura Interna do Scion', slug: 'scion/arquitetura' },
            { label: 'Projeto vs. Repositório & Escopos', slug: 'scion/projetos-e-repos' },
            { label: 'Agentes, Templates, Skills & CLI', slug: 'scion/agentes-templates-skills' },
            { label: 'Anatomia de Um Agente (Raio-X)', slug: 'scion/anatomia-do-agente' },
            { label: 'Interfaces, Estados & Primitivas', slug: 'scion/interfaces-e-primitivas' },
            { label: 'Harnesses, Modelos & Docker', slug: 'scion/harnesses-modelos-docker' },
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
            { label: 'Motor Kaizen na Prática', slug: 'plataforma/kaizen-na-pratica' },
            { label: 'Operação & Triage Dia 2', slug: 'plataforma/operacao-e-triage' },
          ],
        },
        {
          label: 'Referência & Guias',
          items: [
            { label: 'Glossário, Prefixos & Ledger HC-01–15', slug: 'referencia/glossario-e-prefixos' },
            { label: 'ADRs, Invariantes & Dashboards', slug: 'referencia/guias-e-adrs' },
          ],
        },
      ],
    }),
  ],
});
