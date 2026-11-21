// OpenLint custom function: flags operations whose summaries are nearly identical.
//
// Built-in functions look at one value at a time. This rule has to compare every
// operation's summary with every other one, so it needs a custom function.
//
// Input:   the `paths` object.
// Options: threshold, a similarity from 0 to 1 (1 means identical). Default 0.8.

const METHODS = ['get', 'put', 'post', 'delete', 'patch', 'head', 'options', 'trace', 'query'];

// Classic edit distance: the number of single-character edits between two strings.
function editDistance(a, b) {
  let previous = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const current = [i];
    for (let j = 1; j <= b.length; j++) {
      const substitution = previous[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1);
      current[j] = Math.min(previous[j] + 1, current[j - 1] + 1, substitution);
    }
    previous = current;
  }
  return previous[b.length];
}

function similarity(a, b) {
  const longest = Math.max(a.length, b.length);
  return longest === 0 ? 1 : 1 - editDistance(a, b) / longest;
}

const normalize = (summary) => summary.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

export default function distinctSummaries(paths, options, context) {
  const threshold = options?.threshold ?? 0.8;
  const operations = [];
  for (const [path, pathItem] of Object.entries(paths ?? {})) {
    for (const method of METHODS) {
      const operation = pathItem?.[method];
      if (typeof operation?.summary !== 'string') continue;
      operations.push({
        label: operation.operationId ?? `${method.toUpperCase()} ${path}`,
        summary: operation.summary,
        location: [...context.path, path, method, 'summary'],
      });
    }
  }

  const results = [];
  for (let later = 1; later < operations.length; later++) {
    for (let earlier = 0; earlier < later; earlier++) {
      const score = similarity(normalize(operations[later].summary), normalize(operations[earlier].summary));
      if (score >= threshold) {
        results.push({
          message:
            `Summary "${operations[later].summary}" of ${operations[later].label} is ${Math.round(score * 100)}% similar ` +
            `to "${operations[earlier].summary}" of ${operations[earlier].label}. An agent cannot tell them apart.`,
          path: operations[later].location,
        });
      }
    }
  }
  return results;
}
