// Splits ../docs/AGENT_AUTHORING_AND_OPERATIONS.md and ingests core operational guides into
// Starlight pages under src/content/docs/ with source-accurate editUrl frontmatter.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = path.resolve(rootDir, '..');
const guidePath = path.join(repoRoot, 'docs', 'AGENT_AUTHORING_AND_OPERATIONS.md');
const contentRoot = path.join(rootDir, 'src', 'content', 'docs');
const ghRepo = process.env.GITHUB_REPOSITORY || 'carlosmscabral/gcp-fde-factories';
const repoUrl = process.env.DOCS_REPO_URL || `https://github.com/${ghRepo}`;
const GITHUB_BLOB = `${repoUrl}/blob/main`;
const GITHUB_EDIT = `${repoUrl}/edit/main`;
const BASE = (process.env.DOCS_BASE_PATH || `/${ghRepo.split('/')[1]}`).replace(/\/$/, '');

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
    title: 'Motor Kaizen & Unit Economics por PR',
    description: 'Walkthrough completo na loja-pagamentos: coleta 0-token, atribuição de Tokenomics por PR (pr_unit_economics.py), verificação anti-reward-hacking, Escada de 4 Degraus e gate humano.',
    startHeading: '### 12.3 Motor Kaizen',
    endHeading: '### 12.4 Painel de Bolso',
    promoteH4: true,
  },
  {
    slug: 'plataforma/operacao-e-triage',
    title: 'Operação & Triage Dia 2',
    description: 'Painel de bolso do Dia 2, tabela empírica de troubleshooting (HC-01 a Q-02) e checklist de teardown bottom-up até $0.',
    startHeading: '### 12.4 Painel de Bolso',
    endHeading: '# Apêndice A —',
  },
  {
    slug: 'referencia/glossario-e-prefixos',
    title: 'Glossário, Prefixos & Ledger Q-01–Q-06',
    description: 'Convenção dos 3 prefixos (GCP, Hub e Templates), glossário alfabético, histórico das 6 campanhas live Schema v2 (6/6 S1–S6 FRESH) e referências oficiais do Scion.',
    startHeading: '# Apêndice A —',
    endHeading: null,
  },
];

const REFERENCE_DOCS = [
  {
    slug: 'guias/hands-on-walkthrough',
    sourceRel: 'docs/HANDS_ON_WALKTHROUGH.md',
    title: 'Hands-On Walkthrough (Zero → Teardown $0)',
    description: 'Roteiro prático fim a fim para packs generic, adk e gecx pareado com scripts/hands-on-walkthrough.sh.',
  },
  {
    slug: 'guias/platform-hub-setup',
    sourceRel: 'docs/PLATFORM_HUB_SETUP.md',
    title: 'Platform Hub Setup (1 Hub → N Factories)',
    description: 'Separação Phase A (platform-init 1x) vs. Phase B (apply Nx) e isolamento entre múltiplas fábricas no mesmo Hub.',
  },
  {
    slug: 'guias/landing-zone-requirements',
    sourceRel: 'docs/CUSTOMER_LANDING_ZONE_REQUIREMENTS.md',
    title: 'Landing Zone & Org Policies',
    description: 'Requisitos de Landing Zone GCP, topologias 3/2/1 projetos, APIs, Custom Roles e Split-SA.',
  },
  {
    slug: 'guias/enterprise-prerequisites',
    sourceRel: 'deploy/ENTERPRISE_PREREQUISITES.md',
    title: 'Enterprise Prerequisites Checklist',
    description: 'Checklist pré-deploy de Org Policies, CMEK, Shared VPC, WIF e cotas Vertex AI.',
  },
  {
    slug: 'guias/invariantes',
    sourceRel: 'docs/INVARIANTS.md',
    title: 'Invariantes Arquiteturais',
    description: 'Registro completo de invariantes arquiteturais rastreados a ADRs, código e testes automatizados.',
  },
  {
    slug: 'guias/hillclimbing-charter',
    sourceRel: 'docs/HILLCLIMBING_CHARTER.md',
    title: 'Hillclimbing Qualification Charter',
    description: 'Carta de qualificação E2E live no GCP, scorecard e disciplina de teardown até $0.',
  },
  {
    slug: 'guias/qualification-status',
    sourceRel: 'docs/QUALIFICATION_STATUS.md',
    title: 'Status de Qualificação Live (S1–S6)',
    description: 'Matriz de frescor S1–S6 e histórico Schema v2 (Q-*) gerado deterministicamente do ledger.',
  },
  {
    slug: 'guias/upgrade-and-maintenance',
    sourceRel: 'docs/UPGRADE_AND_MAINTENANCE.md',
    title: 'Upgrades, Workarounds & Destilação',
    description: 'Sincronização semanal de upstreams, gate de promoção em 2 etapas, TTL de workarounds e destilação de campo.',
  },
  {
    slug: 'guias/adrs',
    sourceRel: 'docs/adr/README.md',
    title: 'Índice de Architecture Decision Records (ADRs)',
    description: 'Mapa de dependências, terminologia canônica e índice completo dos ADRs do projeto.',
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

function rewriteGuideLinksAndImages(markdown) {
  let text = markdown;
  text = text.replace(/!\[([^\]]*)\]\(assets\/([^)]+)\)/g, `![$1](${BASE}/assets/$2)`);
  text = text.replace(
    /\]\((gcp-factory-architectures\.html)\)/g,
    `](${BASE}/interactive/$1)`,
  );
  text = text.replace(/\(veja o Capítulo 9\)/g, `([veja Harnesses & Docker](${BASE}/scion/harnesses-modelos-docker/))`);

  const internalMap = [
    ['HANDS_ON_WALKTHROUGH.md', `${BASE}/guias/hands-on-walkthrough/`],
    ['PLATFORM_HUB_SETUP.md', `${BASE}/guias/platform-hub-setup/`],
    ['CUSTOMER_LANDING_ZONE_REQUIREMENTS.md', `${BASE}/guias/landing-zone-requirements/`],
    ['../deploy/ENTERPRISE_PREREQUISITES.md', `${BASE}/guias/enterprise-prerequisites/`],
    ['INVARIANTS.md', `${BASE}/guias/invariantes/`],
    ['HILLCLIMBING_CHARTER.md', `${BASE}/guias/hillclimbing-charter/`],
    ['QUALIFICATION_STATUS.md', `${BASE}/guias/qualification-status/`],
    ['UPGRADE_AND_MAINTENANCE.md', `${BASE}/guias/upgrade-and-maintenance/`],
    ['adr/README.md', `${BASE}/guias/adrs/`],
    ['../core-gcp-fde/skills/factory-onboard/SKILL.md', `${GITHUB_BLOB}/core-gcp-fde/skills/factory-onboard/SKILL.md`],
  ];
  for (const [rel, target] of internalMap) {
    text = text.replaceAll(`](${rel})`, `](${target})`);
  }
  return text;
}

function rewriteRelativeLinksToGitHub(markdown, sourceRel) {
  const sourceDir = path.posix.dirname(sourceRel);
  // Rewrite markdown links `[label](relative/path)` outside code fences so Starlight link checker passes cleanly.
  const lines = markdown.split('\n');
  let inFence = false;
  return lines
    .map((line) => {
      if (/^\s*(```|~~~)/.test(line)) {
        inFence = !inFence;
        return line;
      }
      if (inFence) return line;
      return line.replace(/(!?\[[^\]]*\]\()([^)\s]+)(\))/g, (full, pre, rawHref, post) => {
        if (
          rawHref.startsWith('#') ||
          rawHref.startsWith('http://') ||
          rawHref.startsWith('https://') ||
          rawHref.startsWith('mailto:') ||
          rawHref.startsWith('/')
        ) {
          return full;
        }
        const [pathPart, hashPart] = rawHref.split('#');
        if (!pathPart) return full;
        const resolved = path.posix.normalize(path.posix.join(sourceDir, pathPart));
        if (resolved.startsWith('docs/assets/') && resolved.endsWith('.png')) {
          return `${pre}${BASE}/assets/${path.posix.basename(resolved)}${post}`;
        }
        if (resolved === 'docs/gcp-factory-architectures.html') {
          return `${pre}${BASE}/interactive/${path.posix.basename(resolved)}${post}`;
        }
        if (resolved === 'docs/QUALIFICATION_STATUS.md') {
          return `${pre}${BASE}/guias/qualification-status/${post}`;
        }
        const hashSuffix = hashPart ? `#${hashPart}` : '';
        return `${pre}${GITHUB_BLOB}/${resolved}${hashSuffix}${post}`;
      });
    })
    .join('\n');
}

function stripLeadingSectionHeader(chunk) {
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

function stripLeadingH1(markdown) {
  const lines = markdown.trim().split('\n');
  if (lines.length && /^#\s+/.test(lines[0])) {
    lines.shift();
  }
  while (lines.length && lines[0].trim() === '') {
    lines.shift();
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
  body = rewriteGuideLinksAndImages(body);
  body = rewriteRelativeLinksToGitHub(body, 'docs/AGENT_AUTHORING_AND_OPERATIONS.md');

  const frontmatter = [
    '---',
    `title: "${spec.title.replaceAll('"', '\\"')}"`,
    `description: "${spec.description.replaceAll('"', '\\"')}"`,
    `editUrl: "${GITHUB_EDIT}/docs/AGENT_AUTHORING_AND_OPERATIONS.md"`,
    '---',
    '',
  ].join('\n');

  const outPath = path.join(contentRoot, `${spec.slug}.md`);
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, `${frontmatter}${body}\n`, 'utf8');
}

for (const doc of REFERENCE_DOCS) {
  const srcPath = path.join(repoRoot, doc.sourceRel);
  let body = stripLeadingH1(fs.readFileSync(srcPath, 'utf8'));
  body = convertGitHubAlertsToStarlightAsides(body);
  body = rewriteRelativeLinksToGitHub(body, doc.sourceRel);

  const frontmatter = [
    '---',
    `title: "${doc.title.replaceAll('"', '\\"')}"`,
    `description: "${doc.description.replaceAll('"', '\\"')}"`,
    `editUrl: "${GITHUB_EDIT}/${doc.sourceRel}"`,
    '---',
    '',
  ].join('\n');

  const outPath = path.join(contentRoot, `${doc.slug}.md`);
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, `${frontmatter}${body}\n`, 'utf8');
}

console.log(
  `[sync-guide] Generated ${PAGE_SPEC.length} guide pages + ${REFERENCE_DOCS.length} operational reference pages.`,
);
