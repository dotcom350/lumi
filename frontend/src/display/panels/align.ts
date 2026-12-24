/**
 * Which words of a text on screen have been read aloud, from what the assistant has said so far.
 *
 * The spoken words rarely match the text one to one: the reading starts with a greeting, numbers and
 * abbreviations are said in full ("Is. 53:5" -> "Isaías cincuenta y tres cinco"), text in parentheses
 * may be skipped and transcription is imperfect. So the reading position only moves forward, on
 * words that match the text a little ahead of it: short words ("de", "la") only right next to it, a
 * longer jump only when the next spoken word confirms it.
 */

export function fold(word: string): string {
  return word
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^\p{L}\p{N}]+/gu, "");
}

export function keys(text: string): string[] {
  return text.split(/\s+/).map(fold);
}

const NEAR = 3; // short words may only match this close to the position
const FAR = 40; // longer words, this far ahead
const CONFIRM_AFTER = 6; // a jump past this many words needs the next spoken word to match too

/** How many words of `target` (folded keys) have been read, given the spoken text so far. */
export function align(target: string[], spoken: string, from = 0): number {
  const said = keys(spoken).filter(Boolean);
  let pos = from;
  for (let i = 0; i < said.length && pos < target.length; i++) {
    const w = said[i];
    const short = w.length <= 2;
    const starting = pos === from;
    // Short words only count once the reading is under way (a greeting's "el" isn't the text's "Él").
    if (short && starting) continue;
    const limit = Math.min(target.length, pos + (short ? NEAR : w.length <= 3 ? NEAR * 3 : FAR));
    for (let j = pos; j < limit; j++) {
      if (target[j] !== w) continue;
      // The start of the reading, and a jump ahead, need the next spoken word to match as well.
      if (starting || j - pos > CONFIRM_AFTER) {
        const next = said[i + 1];
        if (next === undefined || target[j + 1] !== next) continue;
      }
      pos = j + 1;
      break;
    }
  }
  return pos;
}
