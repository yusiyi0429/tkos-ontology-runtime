import { sourceContext, utc } from './contract.mjs';

// Source's confirmed dates are authoritative; resuming never slides the window forward.
export function selectedSource({ selection, location, device_id, format }) {
  if (selection?.status !== 'active' || !selection.choice?.history || selection.choice.version_scope !== 'authorized_increments'
    || !selection.choice.read_evidence || !selection.choice.transfer_evidence
    || !selection.choice.source.locator.startsWith('local-capture:')) {
    throw new TypeError('Read a current, confirmed local history selection before collecting.');
  }
  const source = { ...location, device_id, format, source_id: selection.choice.source.source_id,
    selection_id: selection.selection_id, selection_version: selection.version, binding: selection.binding,
    history: { from: utc(selection.choice.history.start_at),
      to: selection.choice.history.end_at === null ? null : utc(selection.choice.history.end_at) } };
  sourceContext(source);
  return source;
}

export function selectedHistoryMatches(context, selection) {
  if (selection?.status === 'revoked') return false;
  const actual = selectedSource({ selection, location: {}, device_id: context.device_id, format: context.format });
  return JSON.stringify(sourceContext(actual)) === JSON.stringify(sourceContext(context));
}
