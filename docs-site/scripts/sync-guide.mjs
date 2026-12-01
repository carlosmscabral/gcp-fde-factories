// Splits ../docs/AGENT_AUTHORING_AND_OPERATIONS.md into clean Starlight pages under src/content/docs/
// so the single Markdown guide in docs/ and the Astro Starlight site stay 100% in sync without drift.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const guidePath = path.resolve(rootDir, '..', 'docs', 'AGENT_AUTHORING_AND_OPERATIONS.md');
const contentRoot = path.join(rootDir, 'src', 'content', 'docs');
const GITHUB_BLOB = 'https://github.com/carlosmscabral/gcp-fde-factories/blob/main';
const BASE = '/gcp-fde-factories';

const PAGE_SPEC = [
  {
    slug: 'fundamentos/o-que-e-scion',
    title: 'O Que É o Scion & Nossa Plataforma',
    description: 'Entenda o Scion em 3 minutos (sem jargão) e veja como o gcp-fde-factories o transforma em uma linha de montagem corporativa no Google Cloud.',
    startHeading: '## Capítulo 1 —',
    endHeading: '## Capítulo 3 —',
  },
  {
    slug: 'fundamentos/ciclo-de-vida',
    title: 'Linha do Tempo & Tipos de Hub',
    description: 'Do repositório zero ao primeiro PR supervisionado: os 3 cenários de Hub e o comparativo entre Scion nativo e Phase A / Phase B.',
    startHeading: '## Capítulo 3 —',
    endHeading: '# Bloco II —',
  },
  {
    slug: 'scion/arquitetura',
    title: 'Arquitetura Interna do Scion',
    description: 'Control Plane (Hub) vs. Execução (Runtime Broker + Containers) e o que acontece nos 10 segundos após scion start.',
    startHeading: '## Capítulo 4 —',
    endHeading: '## Capítulo 5 —',
  },
  {
    slug: 'scion/projetos-e-repos',
    title: 'Projeto vs. Repositório, Escopos & Compartilhamento',
    description: 'Projeto vs. Repo, Workspaces, setups Globais (Hub) vs. Por Projeto, precedência de env/secrets/IAM e como (e se devemos) compartilhar agentes entre projetos.',
    startHeading: '## Capítulo 5 —',
    endHeading: '## Capítulo 6 —',
  },
  {
    slug: 'scion/agentes-templates-skills',
    title: 'Agentes, Templates, Skills & CLI',
    description: 'Anatomia de templates, as 4 origens de skills, isolamento de filesystem e mini-tutorial prático de CLI + tmux.',
    startHeading: '## Capítulo 6 —',
    endHeading: '## Capítulo 7 —',
  },
  {
    slug: 'scion/anatomia-do-agente',
    title: 'Anatomia de Um Agente (Raio-X)',
    description: 'Raio-X de dev-pix: cadeia oficial de imagens upstream (ghcr.io/homebrew-scion), boot PID 1 com sciontool init, ordem de leitura e as 10 Platform Skills nativas.',
    startHeading: '## Capítulo 7 —',
    endHeading: '## Capítulo 8 —',
  },
  {
    slug: 'scion/interfaces-e-primitivas',
    title: 'Interfaces, Estados & Primitivas',
    description: 'Web Dashboard via IAP (Console, Chat, Terminals), máquina de estados Phase x Activity, Decisions, Artifacts (Track Changes), Schedules e Delta Watcher.',
    startHeading: '## Capítulo 8 —',
    endHeading: '## Capítulo 9 —',
  },
  {
    slug: 'scion/harnesses-modelos-docker',
    title: 'Harnesses, Modelos & Imagens Customizadas',
    description: 'Harness vs. Harness Config, roteamento Vertex AI, operação normal vs. customização nativa do Scion e pipeline de detecção/build Camada 3 (Dockerfile.customer e -tester).',
    startHeading: '## Capítulo 9 —',
    endHeading: '# Bloco III —',
  },
  {
    slug: 'seguranca/modelo-de-seguranca',
    title: 'Segurança: 4 Eixos, Zero-Key & Split-SA',
    description: 'Os 4 Eixos Ortogonais, AK1 Kernel No-Escalation, emissão de tokens curtos sem chaves JSON (assign + Policy Troubleshooter) e matriz Split-SA no GCP.',
    startHeading: '## Capítulo 10 —',
    endHeading: '# Bloco IV —',
  },
  {
    slug: 'plataforma/onboarding-ai-agent',
    title: 'Setup via AI Coding Agent (/grill-me)',
    description: 'Jornada completa passo a passo usando um AI Coding Agent + skill factory-onboard: scan <2s, /grill-me em 2 blocos, HARD GATE Blueprint Summary, emit e Stage 03 apply.',
    startHeading: '## Capítulo 11 —',
    endHeading: '## Capítulo 12 —',
  },
  {
    slug: 'plataforma/conceitos-e-packs',
    title: 'Conceitos, 3 Packs & Fluxo SEP',
    description: 'Arquitetura em 4 camadas (L0-L3), comparativo generic/adk/gecx, lean vs. full, topologias GCP e fluxo SEP supervisionado.',
    startHeading: '## Capítulo 12 —',
    endHeading: '### 12.3 Motor Kaizen',
  },
  {
    slug: 'plataforma/kaizen-na-pratica',
    title: 'Motor Kaizen Closed-Loop na Prática',
    description: 'Walkthrough completo de uma noite do kaizen-analyst na loja-pagamentos: coleta 0-token, verificação de rollback/anti-reward-hacking, Escada de 4 Degraus, delegação Option A e gate humano.',
    startHeading: '### 12.3 Motor Kaizen',
    endHeading: '### 12.4 Painel de Bolso',
    promoteH4: true,
  },
  {
    slug: 'plataforma/operacao-e-triage',
    title: 'Operação & Triage Dia 2',
    description: 'Painel de bolso do Dia 2, tabela empírica de troubleshooting (HC-01 a HC-15) e checklist de teardown bottom-up até $0.',
    startHeading: '### 12.4 Painel de Bolso',
    endHeading: '# Apêndice A —',
  },
  {
    slug: 'referencia/glossario-e-prefixos',
    title: 'Glossário, Prefixos & Ledger HC-01–15',
    description: 'Convenção dos 3 prefixos (GCP, Hub e Templates), glossário alfabético, histórico das 15 campanhas live e referências oficiais do Scion.',
    startHeading: '# Apêndice A —',
    endHeading: null,
  },
];

function convertGitHubAlertsToStarlightAsides(markdown) {
  const lines = markdown.split('\n');
  const out = [];
  const kindMap = {
    TIP: 'tip',
    NOTE: 'note',
    IMPORTANT: 'note[Importante]',
    WARNING: 'caution',
    CAUTION: 'danger',
  };

  let i = 0;
  while (i < lines.length) {
    const match = lines[i].match(/^>\s*\[!(TIP|NOTE|IMPORTANT|WARNING|CAUTION)\]\s*$/);
    if (!match) {
      out.push(lines[i]);
      i += 1;
      continue;
    }
    const directive = kindMap[match[1]];
    out.push(`:::${directive}`);
    i += 1;
    while (i < lines.length && lines[i].startsWith('>')) {
      out.push(lines[i].replace(/^>\s?/, ''));
      i += 1;
    }
    out.push(':::');
  }
  return out.join('\n');
}

function rewriteLinksAndImages(markdown) {
  let text = markdown;

  // Rewrite local guide images -> public/assets served under base URL.
  text = text.replace(/!\[([^\]]*)\]\(assets\/([^)]+)\)/g, `![$1](${BASE}/assets/$2)`);

  // Rewrite interactive HTML walkthroughs -> public/interactive served under base URL.
  text = text.replace(
    /\]\((gcp-factory-architectures\.html|hillclimbing-dashboard\.html)\)/g,
    `](${BASE}/interactive/$1)`,
  );

  // Rewrite internal chapter prose references.
  text = text.replace(/\(veja o Capítulo 9\)/g, `([veja Harnesses & Docker](${BASE}/scion/harnesses-modelos-docker/))`);

  // Rewrite relative repo docs/skill links to canonical GitHub blob URLs.
  const repoLinkRewrites = [
    ['../core-gcp-fde/skills/factory-onboard/SKILL.md', `${GITHUB_BLOB}/core-gcp-fde/skills/factory-onboard/SKILL.md`],
    ['../deploy/ENTERPRISE_PREREQUISITES.md', `${GITHUB_BLOB}/deploy/ENTERPRISE_PREREQUISITES.md`],
    ['HANDS_ON_WALKTHROUGH.md', `${GITHUB_BLOB}/docs/HANDS_ON_WALKTHROUGH.md`],
    ['PLATFORM_HUB_SETUP.md', `${GITHUB_BLOB}/docs/PLATFORM_HUB_SETUP.md`],
    ['CUSTOMER_LANDING_ZONE_REQUIREMENTS.md', `${GITHUB_BLOB}/docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md`],
    ['INVARIANTS.md', `${GITHUB_BLOB}/docs/INVARIANTS.md`],
    ['HILLCLIMBING_CHARTER.md', `${GITHUB_BLOB}/docs/HILLCLIMBING_CHARTER.md`],
    ['adr/README.md', `${GITHUB_BLOB}/docs/adr/README.md`],
  ];
  for (const [rel, abs] of repoLinkRewrites) {
    text = text.replaceAll(`](${rel})`, `](${abs})`);
  }

  return text;
}

function stripLeadingSectionHeader(chunk) {
  // Remove redundant top H1/H2/H3 matching Starlight's generated page title and trailing horizontal rules.
  const lines = chunk.trim().split('\n');
  if (lines.length && /^#{1,3}\s+(Capítulo \d+|Apêndice A|12\.3|12\.4)/.test(lines[0])) {
    lines.shift();
  }
  while (lines.length && (lines[0].trim() === '' || lines[0].trim() === '---')) {
    lines.shift();
  }
  while (lines.length && (lines[lines.length - 1].trim() === '' || lines[lines.length - 1].trim() === '---')) {
    lines.pop();
  }
  return lines.join('\n');
}

const rawGuide = fs.readFileSync(guidePath, 'utf8');

for (const spec of PAGE_SPEC) {
  const startIdx = rawGuide.indexOf(spec.startHeading);
  if (startIdx === -1) {
    throw new Error(`Could not locate startHeading '${spec.startHeading}' in ${guidePath}`);
  }
  const endIdx = spec.endHeading ? rawGuide.indexOf(spec.endHeading, startIdx + spec.startHeading.length) : rawGuide.length;
  if (endIdx === -1) {
    throw new Error(`Could not locate endHeading '${spec.endHeading}' after '${spec.startHeading}'`);
  }

  let body = stripLeadingSectionHeader(rawGuide.slice(startIdx, endIdx));
  if (spec.promoteH4) {
    body = body.replace(/^#### /gm, '## ');
  }
  body = convertGitHubAlertsToStarlightAsides(body);
  body = rewriteLinksAndImages(body);

  const frontmatter = [
    '---',
    `title: "${spec.title.replaceAll('"', '\\"')}"`,
    `description: "${spec.description.replaceAll('"', '\\"')}"`,
    '---',
    '',
  ].join('\n');

  const outPath = path.join(contentRoot, `${spec.slug}.md`);
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, `${frontmatter}${body}\n`, 'utf8');
}

console.log(`[sync-guide] Generated ${PAGE_SPEC.length} Starlight pages from docs/AGENT_AUTHORING_AND_OPERATIONS.md.`);
