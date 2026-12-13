/**
 * Autocorrect for a word just typed. Pure helpers, so they run in the browser (window.LifeInboxSpelling)
 * and in Node for tests, without a build step.
 *
 * A word is changed only when it is clearly a typo:
 *   * it is in the list of common misspellings ("teh" -> "the", "dont" -> "don't"), or
 *   * it is not a real English word, not a word you have written before, not Hinglish, not a name, and
 *     exactly one real word is a single slip away (two letters swapped, a letter missed, one typed twice,
 *     or a key next to the right one). Long words may be two slips away. When two words fit about
 *     equally, nothing changes.
 * Words you un-correct (Backspace right after) are never changed again.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.LifeInboxSpelling = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  const LETTERS = 'abcdefghijklmnopqrstuvwxyz';
  const VOWELS = 'aeiou';
  const ROWS = ['qwertyuiop', 'asdfghjkl', 'zxcvbnm'];
  // Keys next to each other on a QWERTY keyboard (same row, and the rows above and below)
  const NEAR = {};
  ROWS.forEach((row, r) => [...row].forEach((key, c) => {
    const near = new Set();
    for (const [dr, dc] of [[0, -1], [0, 1], [-1, 0], [-1, 1], [1, -1], [1, 0]]) {
      const k = (ROWS[r + dr] || '')[c + dc];
      if (k) near.add(k);
    }
    NEAR[key] = near;
  }));
  const TIER_SCORE = {1: 50, 2: 30, 3: 10};
  const DOUBLED = new Set(['the', 'a', 'an', 'to', 'and', 'of', 'in', 'is', 'for', 'on', 'at', 'it', 'my', 'with']);

  /** "@10" / "@20" / "@35" sections of words-en.txt -> Map(word -> 1 | 2 | 3), 1 being most common. */
  function parseWordList(text) {
    const tiers = new Map();
    let tier = 1;
    for (const line of text.split('\n')) {
      if (!line || line[0] === '#') continue;
      if (line[0] === '@') { tier = {'@10': 1, '@20': 2, '@35': 3}[line.trim()] || 3; continue; }
      if (!tiers.has(line)) tiers.set(line, tier);
    }
    return tiers;
  }

  // Every word one slip away, with how likely that slip is as a typo (1 = very). With anyKey, a wrong key
  // anywhere on the keyboard counts too (rarer, so it weighs little); used only for long words, two slips deep.
  function slips(word, anyKey = false) {
    const out = new Map();
    const add = (w, weight) => { if (w && (out.get(w) || 0) < weight) out.set(w, weight); };
    for (let i = 0; i < word.length; i++) {
      // a letter typed twice ("meetting") is a likelier slip than any extra letter
      add(word.slice(0, i) + word.slice(i + 1), word[i] === word[i - 1] || word[i] === word[i + 1] ? 1 : 0.75);
      if (i < word.length - 1) add(word.slice(0, i) + word[i + 1] + word[i] + word.slice(i + 2), 1);
      for (const c of LETTERS) {
        if (c === word[i]) continue;
        const near = NEAR[word[i]] && NEAR[word[i]].has(c);
        const vowels = VOWELS.includes(c) && VOWELS.includes(word[i]);
        if (near || vowels) add(word.slice(0, i) + c + word.slice(i + 1), near ? 0.85 : 0.7);
        else if (anyKey) add(word.slice(0, i) + c + word.slice(i + 1), 0.45);
      }
    }
    for (let i = 0; i <= word.length; i++) {
      for (const c of LETTERS) add(word.slice(0, i) + c + word.slice(i), 0.9);
    }
    return out;
  }

  // Every word two slips away (only for long words, and only real, common words count)
  function twoSlips(word) {
    const out = new Map();
    for (const [once, w1] of slips(word, true)) {   // a far key is allowed for one of the two slips
      for (const [twice, w2] of slips(once)) {
        const weight = w1 * w2 * 0.6;
        if ((out.get(twice) || 0) < weight) out.set(twice, weight);
      }
    }
    return out;
  }

  /**
   * dict:   Map(word -> tier) from parseWordList
   * mine:   Map(lowercase word -> {form, n}) of words the person has written
   * next:   {word: [[nextWord, count], ...]} from their notes
   * fixes:  {misspelling: correct}
   * keep:   words never to change (Hinglish, and words they un-corrected)
   */
  function createSpeller({dict = new Map(), mine = new Map(), next = {}, fixes = {}, keep = []} = {}) {
    const kept = new Set([...keep].map(w => w.toLowerCase()));
    // A misspelling saved in your notes ("tommorow") is not one of your words
    mine = new Map([...mine].filter(([w]) => !fixes[w]));

    const score = (candidate, prev) => {
      const own = mine.get(candidate);
      // your own words win; a real word you use beats a made-up one you use as often
      let s = own && own.n >= 2 ? 100 + own.n + (dict.has(candidate) ? 20 : 0) : TIER_SCORE[dict.get(candidate)] || 0;
      if (prev && s) {
        const follows = (next[prev] || []).find(([w]) => w.toLowerCase() === candidate);
        if (follows) s += 40;
      }
      return s;
    };

    const best = (options, prev, {commonOnly = false} = {}) => {
      const ranked = [];
      for (const [candidate, weight] of options) {
        const tier = dict.get(candidate);
        const own = mine.get(candidate);
        if (commonOnly && !(own && own.n >= 2) && !(tier && tier <= 2)) continue;
        const s = score(candidate, prev) * weight;
        if (s > 0) ranked.push([candidate, s]);
      }
      ranked.sort((a, b) => b[1] - a[1]);
      if (!ranked.length) return null;
      // two about equally likely words: we can't tell which was meant, so change nothing
      if (ranked[1] && ranked[1][1] * 1.5 > ranked[0][1]) return null;
      return ranked[0][0];
    };

    const common = w => { const own = mine.get(w); return (own && own.n >= 2) || (dict.get(w) || 9) <= 2; };
    // "dinnersfss" (a real word, then a few keys hit by accident) -> "dinners";
    // "notesapp" (two words, no space) -> "notes app"
    function tidyTail(low) {
      for (let cut = low.length - 1; cut >= 4 && low.length - cut <= 3; cut--) {
        const head = low.slice(0, cut), tail = low.slice(cut);
        const headOk = common(head) || (dict.get(head) === 3 && head.length >= 6);
        if (!headOk) continue;
        if (tail.length >= 2 && (common(tail) || dict.has(tail) || kept.has(tail))) return `${head} ${tail}`;
        // only keys hit by accident are dropped: no vowel in them ("fss"), or one key held down ("sss")
        if (!/[aeiouy]/.test(tail) || /^(.)\1+$/.test(tail)) return head;
        return null;
      }
      return null;
    }

    /** The corrected word, or null to leave it. sentenceStart: the word starts a sentence (or the note). */
    function correct(word, {prev = '', sentenceStart = false} = {}) {
      if (!word || !/^[A-Za-z][A-Za-z']*$/.test(word)) return null;
      const low = word.toLowerCase();
      if (kept.has(low)) return null;
      const lower = word === low;
      const capitalised = !lower && word[0] !== low[0] && word.slice(1) === low.slice(1);
      // ALL CAPS, MixedCase, or a capital in the middle of a sentence (most likely a name): leave it
      if (!lower && !(capitalised && sentenceStart) && !(fixes[low] && capitalised)) return null;
      let fixed = fixes[low];
      if (!fixed) {
        if (low.length < 4 || dict.has(low) || mine.has(low)) return null;
        prev = (prev || '').toLowerCase();
        fixed = best(slips(low), prev, {commonOnly: low.length < 6});
        // two slips deep only for 7 to 11 letters: longer words would make typing stutter
        if (!fixed && low.length >= 7 && low.length <= 11) fixed = best(twoSlips(low), prev, {commonOnly: true});
        if (!fixed && low.length >= 7) fixed = tidyTail(low);
        if (!fixed) return null;
        const own = mine.get(fixed);
        if (own && own.form !== fixed) fixed = own.form;  // a name keeps its capital
      }
      if (word.length > 1 && word === word.toUpperCase()) fixed = fixed.toUpperCase();
      else if (capitalised) fixed = fixed[0].toUpperCase() + fixed.slice(1);
      return fixed === word ? null : fixed;
    }

    /** "the the" -> true: a small word typed twice in a row */
    function isDoubled(word, prev) {
      return !!prev && word.toLowerCase() === prev.toLowerCase() && DOUBLED.has(word.toLowerCase());
    }

    return {correct, isDoubled, keep: w => kept.add(w.toLowerCase()), kept};
  }

  return {parseWordList, createSpeller, slips};
});
