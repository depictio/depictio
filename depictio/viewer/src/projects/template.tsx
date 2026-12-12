import React from 'react';
import { Anchor, Avatar, Badge, Box, Group, Stack, Text, Tooltip } from '@mantine/core';

import type { ParsedTemplate, ProjectListEntry } from 'depictio-react-core';
import { parseTemplateOrigin, readTemplateRevision, useIsStaticBundle, appUrl } from 'depictio-react-core';

/** Template identifiers are parsed and matched in `depictio-react-core`
 *  (`templateFilter.ts`), where both listings' filters can share the rules and
 *  a unit test can hold them still. Re-exported here so the components that
 *  already reach for this module keep their import path. */
export type { ParsedTemplate };
export { parseTemplateOrigin };

/** Parse a project's `template_origin` (e.g. `nf-core/viralrecon/3.0.0`) into
 *  source/repo/version. Returns null when the project wasn't created from a
 *  template. */
export function parseTemplate(project: ProjectListEntry): ParsedTemplate | null {
  return parseTemplateOrigin(project.template_origin);
}

/** The source of the templates the Project Builder makes (``custom/<name>``):
 *  defined for one project, so no docs page exists for them. */
export const BUILDER_TEMPLATE_SOURCE = 'custom';

function isBuilderTemplate(parsed: ParsedTemplate): boolean {
  return parsed.source.toLowerCase() === BUILDER_TEMPLATE_SOURCE;
}

/** Build the depictio-docs page URL for a parsed template. Pattern:
 *  ``https://depictio.github.io/depictio-docs/stable/pipeline-templates/{source}/{repo}/``
 *  Falls back to the templates index when there's no repo segment; null for a
 *  Project Builder template, which has no page. */
export function templateDocsUrl(parsed: ParsedTemplate): string | null {
  if (isBuilderTemplate(parsed)) return null;
  const base = 'https://depictio.github.io/depictio-docs/stable/pipeline-templates';
  if (parsed.source && parsed.repo) {
    return `${base}/${parsed.source}/${parsed.repo}/`;
  }
  return `${base}/`;
}

const LOGO = (name: string) => `${import.meta.env.BASE_URL}logos/workflows/${name}`;

const BrandImg: React.FC<{ src: string; alt: string; size?: number }> = ({
  src,
  alt,
  size = 22,
}) => (
  <img
    src={appUrl(src)}
    alt={alt}
    width={size}
    height={size}
    style={{ objectFit: 'contain', display: 'block' }}
  />
);

const NfCoreLogo: React.FC<{ size?: number }> = ({ size = 22 }) => (
  <BrandImg src={appUrl(LOGO('nf-core.png'))} alt="nf-core" size={size} />
);
const SnakemakeLogo: React.FC<{ size?: number }> = ({ size = 22 }) => (
  <BrandImg src={appUrl(LOGO('snakemake.svg'))} alt="Snakemake" size={size} />
);
const GalaxyLogo: React.FC<{ size?: number }> = ({ size = 22 }) => (
  <BrandImg src={appUrl(LOGO('galaxy.png'))} alt="Galaxy" size={size} />
);
const IwcLogo: React.FC<{ size?: number }> = ({ size = 22 }) => (
  <BrandImg src={appUrl(LOGO('iwc.png'))} alt="IWC" size={size} />
);

interface SourceMeta {
  color: string;
  Logo?: React.FC<{ size?: number }>;
  initials?: string;
}

/** Registry of well-known template sources. New sources slot in here and
 *  inherit the chip rendering. The chip's homepage link points to the
 *  depictio-docs page for the template (see ``templateDocsUrl``). */
const TEMPLATE_SOURCES: Record<string, SourceMeta> = {
  'nf-core': { color: 'green', Logo: NfCoreLogo, initials: 'NF' },
  'snakemake-workflows': { color: 'blue', Logo: SnakemakeLogo, initials: 'SW' },
  galaxy: { color: 'orange', Logo: GalaxyLogo, initials: 'GX' },
  iwc: { color: 'grape', Logo: IwcLogo, initials: 'IW' },
  bioconda: { color: 'teal', initials: 'BC' },
  depictio: { color: 'grape', initials: 'DE' },
  [BUILDER_TEMPLATE_SOURCE]: { color: 'teal', initials: 'PB' },
};

function sourceMeta(source: string): SourceMeta {
  return (
    TEMPLATE_SOURCES[source.toLowerCase()] || {
      color: 'gray',
      initials: source.replace(/[^a-zA-Z0-9]/g, '').slice(0, 2).toUpperCase() || '??',
    }
  );
}

/** A template source's brand mark on its own — no version pill, no link.
 *  For headers that already name the template in text (the run-parameters
 *  modal), where the full chip would repeat what the title says. */
export const TemplateSourceLogo: React.FC<{ source: string; size?: number }> = ({
  source,
  size = 22,
}) => {
  const meta = sourceMeta(source);
  // A static bundle opens from file://, where `logos/workflows/*` resolves to
  // nothing next to the file: the initials stand in rather than a broken image.
  const Logo = useIsStaticBundle() ? undefined : meta.Logo;
  return Logo ? (
    <Box
      w={size}
      h={size}
      style={{
        borderRadius: '50%',
        overflow: 'hidden',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        flexShrink: 0,
      }}
    >
      <Logo size={size} />
    </Box>
  ) : (
    <Avatar
      size={size}
      radius="xl"
      color={meta.color}
      variant="filled"
      style={{ fontSize: Math.round(size * 0.45), fontWeight: 700 }}
    >
      {meta.initials}
    </Avatar>
  );
};

/** Workflow engines with a known mark, keyed by the engine name the server
 *  reports (`nextflow`, `snakemake`, `galaxy`). */
const ENGINES: Record<string, { label: string; logo?: string }> = {
  nextflow: { label: 'Nextflow', logo: 'nextflow.png' },
  snakemake: { label: 'Snakemake', logo: 'snakemake.svg' },
  galaxy: { label: 'Galaxy', logo: 'galaxy.png' },
  cwl: { label: 'CWL' },
  python: { label: 'Python' },
};

/** A workflow as the chips name it: its name, engine and catalog (nf-core...). */
export interface ChipWorkflow {
  name: string;
  engine?: string | null;
  catalog?: string | null;
}

/** A project's workflows as the chips name them, every one of them (a Python
 *  workflow included), from the project's `workflows`. */
export function projectWorkflows(project: ProjectListEntry): ChipWorkflow[] {
  const list = Array.isArray(project.workflows) ? project.workflows : [];
  return list.map((w) => {
    const raw = w as { name?: unknown; engine?: unknown; catalog?: unknown };
    const engine = raw.engine && typeof raw.engine === 'object' ? (raw.engine as { name?: unknown }).name : raw.engine;
    const catalog = raw.catalog && typeof raw.catalog === 'object' ? (raw.catalog as { name?: unknown }).name : null;
    return {
      name: typeof raw.name === 'string' ? raw.name : '',
      engine: typeof engine === 'string' ? engine : null,
      catalog: typeof catalog === 'string' ? catalog : null,
    };
  });
}

/** An engine as written for a reader: `Nextflow` for `nextflow`. */
export function engineLabel(engine: string): string {
  return ENGINES[engine.toLowerCase()]?.label ?? engine;
}

/** A workflow engine's mark, or nothing when the engine has none. */
export const WorkflowEngineLogo: React.FC<{ engine: string; size?: number }> = ({
  engine,
  size = 16,
}) => {
  const logo = ENGINES[engine.toLowerCase()]?.logo;
  // No served logos in a static bundle (see TemplateSourceLogo).
  const isStatic = useIsStaticBundle();
  return logo && !isStatic ? <BrandImg src={appUrl(LOGO(logo))} alt={engineLabel(engine)} size={size} /> : null;
};

/** Shared chip that renders a template's brand mark (or letter fallback) +
 *  version pill, wrapped in an anchor pointing to the depictio-docs page for
 *  that template. The Anchor stops click propagation so opening the link
 *  doesn't toggle a surrounding accordion. */
export const TemplateChip: React.FC<{
  parsed: ParsedTemplate;
  /** Verbose mode renders the source/repo text alongside the chip. */
  verbose?: boolean;
  /** Quiet rendering for the Glass listings: the brand mark, then the
   *  pipeline and its version as muted monospace text, no version badge. */
  plain?: boolean;
  /** The project's workflows, named in place of a Project Builder project's
   *  internal id (`custom/<slug>`), which is no pipeline. */
  workflows?: ChipWorkflow[];
}> = ({ parsed, verbose, plain, workflows }) => {
  if (isBuilderTemplate(parsed)) {
    return <CustomWorkflowsChip workflows={workflows ?? []} plain={plain} />;
  }
  const meta = sourceMeta(parsed.source);
  const docsUrl = templateDocsUrl(parsed);
  const tooltipLabel = (
    <Stack gap={2}>
      <Text size="xs" fw={600}>
        Pipeline
      </Text>
      <Text size="xs" ff="monospace">
        {parsed.full}
      </Text>
      <Text size="xs" c="dimmed">
        Read with the Depictio template for it: open its docs
      </Text>
    </Stack>
  );

  const version = parsed.version ? `v${parsed.version.replace(/^v/i, '')}` : '';
  const plainChip = (
    <Group gap={6} wrap="nowrap" className="dc-template" style={{ minWidth: 0 }}>
      <TemplateSourceLogo source={parsed.source} size={18} />
      <span className="dc-template-text">
        {verbose ? (parsed.repo ? `${parsed.source}/${parsed.repo}` : parsed.source) : parsed.repo || parsed.source}
        {version && <span className="dc-template-version"> {version}</span>}
      </span>
    </Group>
  );

  const chip = plain ? plainChip : (
    <Group gap={4} wrap="nowrap" style={{ flexShrink: 0 }}>
      <TemplateSourceLogo source={parsed.source} size={22} />
      {parsed.version && (
        <Badge
          color={meta.color}
          variant="light"
          size="xs"
          radius="sm"
          style={{ textTransform: 'none', fontWeight: 600 }}
        >
          v{parsed.version.replace(/^v/i, '')}
        </Badge>
      )}
      {verbose && (
        <Text size="xs" c="dimmed" ff="monospace" truncate>
          {parsed.repo ? `${parsed.source}/${parsed.repo}` : parsed.source}
        </Text>
      )}
    </Group>
  );

  return (
    <Tooltip
      label={tooltipLabel}
      withArrow
      position="top"
      withinPortal
      // Delays let the cursor traverse from the chip to nearby UI without
      // the tooltip thrashing; closeDelay > openDelay means the tip stays
      // around long enough to read after a quick hover. The tooltip itself
      // doesn't intercept clicks (events=false) — clicks always reach the
      // underlying Anchor.
      openDelay={150}
      closeDelay={120}
      events={{ hover: true, focus: true, touch: false }}
    >
      {docsUrl ? (
        <Anchor
          href={docsUrl}
          target="_blank"
          rel="noreferrer"
          underline="never"
          onClick={(e) => e.stopPropagation()}
          style={{ display: 'inline-flex', alignItems: 'center' }}
        >
          {chip}
        </Anchor>
      ) : (
        <Box style={{ display: 'inline-flex', alignItems: 'center' }}>{chip}</Box>
      )}
    </Tooltip>
  );
};

/** The revision of the template a project was ingested with ("template v1.2.0"),
 *  beside the chip, whose version is the pipeline's. Nothing for a project whose
 *  `template_origin` records no revision. */
export const TemplateRevisionBadge: React.FC<{ origin: unknown }> = ({ origin }) => {
  const revision = readTemplateRevision(origin);
  if (!revision) return null;
  return (
    <Tooltip
      withArrow
      withinPortal
      multiline
      w={260}
      label={`${revision.templateId}, revision ${revision.version}. The pipeline setup's own version, bumped when its data collections or dashboards change; the version in the chip is the pipeline's.`}
    >
      <Badge
        variant="outline"
        color="gray"
        size="sm"
        radius="sm"
        data-testid="project-template-revision"
        style={{ textTransform: 'none', fontWeight: 600 }}
      >
        template v{revision.version}
      </Badge>
    </Tooltip>
  );
};

/** A Project Builder project: its own workflows, not a pipeline's template. */
export const CustomWorkflowsChip: React.FC<{
  workflows: ChipWorkflow[];
  plain?: boolean;
}> = ({ workflows, plain }) => {
  const named = workflows.filter((w) => w.name.trim());
  const engine = named.find((w) => w.engine)?.engine ?? null;
  // The workflow's catalog mark (nf-core...) wins over its engine's.
  const catalog = named.map((w) => w.catalog?.toLowerCase()).find((c) => c && TEMPLATE_SOURCES[c]?.Logo) ?? null;
  const label = named.length ? named.map((w) => w.name).join(', ') : 'Custom workflows';
  return (
    <Tooltip
      label={
        <Stack gap={2}>
          <Text size="xs" fw={600}>
            Custom workflows
          </Text>
          {named.map((w) => (
            <Text key={w.name} size="xs">
              {w.name}
              {w.engine ? ` (${engineLabel(w.engine)})` : ''}
            </Text>
          ))}
          <Text size="xs" c="dimmed">
            Defined in the Project Builder
          </Text>
        </Stack>
      }
      withArrow
      position="top"
      withinPortal
      openDelay={150}
    >
      <Group gap={6} wrap="nowrap" className={plain ? 'dc-template' : undefined} style={{ minWidth: 0 }}>
        {catalog ? (
          <TemplateSourceLogo source={catalog} size={plain ? 18 : 22} />
        ) : engine && ENGINES[engine.toLowerCase()]?.logo ? (
          <WorkflowEngineLogo engine={engine} size={plain ? 16 : 18} />
        ) : (
          <TemplateSourceLogo source={BUILDER_TEMPLATE_SOURCE} size={plain ? 18 : 22} />
        )}
        <Text size="xs" c="dimmed" truncate className={plain ? 'dc-template-text' : undefined}>
          {label}
          {engine ? ` · ${engineLabel(engine)}` : ''}
        </Text>
      </Group>
    </Tooltip>
  );
};
