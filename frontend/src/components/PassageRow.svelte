<script lang="ts">
  import { formatClock } from '../lib/clock';
  import { pieceLabel } from '../lib/pieceLabel';
  import type { PieceSummary, PracticePassage, SegmentDisposition } from '../lib/types';

  interface Props {
    passage: PracticePassage;
    tint: string | null;
    displayName: string | null;
    disposition?: SegmentDisposition | null;
    pieces: PieceSummary[];
    pieceNames: Map<number, string>;
    busy: boolean;
    onLabelPassage: (attemptIds: number[], pieceId: number | null) => void;
  }

  let {
    passage,
    tint,
    displayName,
    disposition = null,
    pieces,
    pieceNames,
    busy,
    onLabelPassage,
  }: Props = $props();
</script>

<li
  class="passage"
  class:technique={disposition === 'technique'}
  class:ignored={disposition === 'ignored'}
  data-passage={passage.attempt_ids[0] ?? passage.start_ms}
  data-disposition={disposition ?? undefined}
>
  <div class="head row wrap">
    <span class="pill mono">
      {passage.attempts}
      {passage.attempts === 1 ? 'attempt' : 'attempts'}
    </span>
    <span class="mono range">
      {formatClock(passage.start_ms / 1000)}–{formatClock(passage.end_ms / 1000)}
    </span>
    {#if tint}
      <span class="swatch" style="background: {tint}" aria-hidden="true"></span>
    {/if}
    {#if disposition === 'technique'}
      <span class="pill accent" data-disposition-badge="technique">Technique</span>
    {:else if disposition === 'ignored'}
      <span class="pill" data-disposition-badge="ignored">Ignored</span>
    {/if}
    <strong>
      {disposition === 'technique'
        ? 'technique'
        : disposition === 'ignored'
          ? 'ignored'
          : passage.piece_id === null
            ? 'unidentified'
            : (displayName ?? 'unidentified')}
    </strong>
  </div>
  <!-- Labelling the passage labels every member attempt: the label lives on the
       segments, so this is the route that already exists sent once per member, and
       there is no group to keep in step with them. -->
  <div class="row wrap controls">
    <select
      aria-label="Piece for this passage"
      disabled={busy}
      value={passage.piece_id ?? ''}
      onchange={(event) => {
        const value = (event.currentTarget as HTMLSelectElement).value;
        onLabelPassage(
          passage.attempt_ids,
          value === '' ? null : Number(value),
        );
      }}
    >
      <option value="">— label all {passage.attempts} —</option>
      {#each pieces as piece (piece.id)}
        <option value={piece.id}>{pieceNames.get(piece.id) ?? pieceLabel(piece)}</option>
      {/each}
    </select>
    <span class="muted small">
      one decision for the whole passage — it writes to each attempt below
    </span>
  </div>
</li>

<style>
  /* The row the player thinks in. The attempts it groups are the .segment cards beneath. */
  .passage {
    display: flex;
    flex-direction: column;
    gap: 0.35rem;
    padding: 0.45rem 0.55rem;
    border: 1px solid var(--accent);
    border-radius: 8px;
    background: var(--surface);
  }

  .passage.technique {
    border-color: var(--accent-line);
    border-left: 3px solid var(--accent);
  }

  .passage.ignored {
    opacity: 0.65;
    border-style: dashed;
    border-color: var(--line);
    background: var(--surface-2);
  }

  .swatch {
    display: inline-block;
    flex: none;
    width: 0.7rem;
    height: 0.7rem;
    border-radius: 2px;
  }

  .range {
    font-size: 0.84rem;
  }

  .controls {
    gap: 0.45rem;
  }

  select {
    max-width: 16rem;
  }

  .small {
    font-size: 0.78rem;
  }
</style>
