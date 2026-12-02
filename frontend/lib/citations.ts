import type { SourceLink } from "./types";

export const chunkReference = /\[(chunk-\d{1,19})\](?!\()/g;
const bracketedText = /\[[^\[\]\r\n]+\]/g;

export function draftCitationIds(body: string) {
  return [...new Set(Array.from(body.matchAll(chunkReference), match => match[1]))];
}

export function citationLabel(source: SourceLink) {
  const heading = source.headings?.at(-1)?.trim();
  const section = heading?.match(/^раздел\s+(\d+(?:\.\d+)*)\b/i) ?? heading?.match(/^(\d+(?:\.\d+)*)\.\s/);
  const location = section ? `разд. ${section[1]}` : heading || (
    source.pages?.length ? `стр. ${source.pages.join(", ")}` : undefined
  );
  return [source.title, location].filter(Boolean).join(" · ");
}

export function editCitationText(body: string, sources: ReadonlyMap<string, SourceLink>) {
  const occupied = new Set(body.match(bracketedText));
  const labels = new Map<string, string>();
  const references = new Map<string, string>();
  const text = body.replace(chunkReference, (token, id: string) => {
    const previous = labels.get(id);
    if (previous) return previous;
    const source = sources.get(id);
    const title = source ? citationLabel(source).replace(/[\[\]\r\n]+/g, " ").trim() : "Источник";
    let label = `[${title || "Источник"}]`;
    for (let ordinal = 2; occupied.has(label); ordinal++) label = `[${title || "Источник"} · ${ordinal}]`;
    occupied.add(label);
    labels.set(id, label);
    references.set(label, token);
    return label;
  });
  return { text, references };
}

export function restoreCitationText(text: string, references: ReadonlyMap<string, string>) {
  return text.replace(bracketedText, label => references.get(label) ?? label);
}
