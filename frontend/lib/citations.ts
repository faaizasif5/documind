/**
 * Citation markers in answers. Keep in step with `parse_cited_numbers` in the backend's
 * `app/services/rag.py`.
 */

/** A whole bracketed citation, including grouped ones like "[Source 1, Source 2]". */
export const CITATION_BLOCK_PATTERN = /\[\s*Sources?\b[^\]]*\]/gi;

/** Only numbers that follow the word "Source": a block can also hold page numbers or filenames. */
const REFERENCE_PATTERN = /\bSources?\s+(\d+(?:(?:\s*(?:,|;|&|-|\band\b))+\s*\d+)*)/gi;

export function citedNumbers(block: string): number[] {
  const numbers = Array.from(block.matchAll(REFERENCE_PATTERN)).flatMap((match) =>
    (match[1].match(/\d+/g) ?? []).map(Number),
  );
  return Array.from(new Set(numbers));
}

export interface CheckedAnswer {
  content: string;
  /** Distinct source numbers the answer cited that were never offered to it. */
  removed: number;
}

/** Drop citations of sources that don't exist, leaving the rest of the answer as written. */
export function removeUnknownCitations(content: string, known: number[]): CheckedAnswer {
  const unknown = new Set<number>();
  const checked = content.replace(
    /[ \t]*\[\s*Sources?\b[^\]]*\]/gi,
    (marker) => {
      const numbers = citedNumbers(marker);
      const valid = numbers.filter((number) => known.includes(number));
      if (valid.length === numbers.length) {
        return marker;
      }
      numbers.filter((number) => !known.includes(number)).forEach((n) => unknown.add(n));
      if (valid.length === 0) {
        return "";
      }
      const space = marker.startsWith("[") ? "" : " ";
      return space + valid.map((number) => `[Source ${number}]`).join("");
    },
  );
  return { content: checked, removed: unknown.size };
}
