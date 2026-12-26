pattern => {
  const url = location.href;
  if (!pattern.includes('*')) return url.includes(pattern) ? url : null;
  const parts = pattern.split(/\*+/);
  const suffix = parts.pop();
  if (!url.startsWith(parts[0]) || !url.endsWith(suffix)) return null;
  let start = parts[0].length;
  for (let i = 1; i < parts.length; i++) {
    const at = url.indexOf(parts[i], start);
    if (at < 0) return null;
    start = at + parts[i].length;
  }
  return start <= url.length - suffix.length ? url : null;
}
