interface DiffViewProps {
  mtlText: string;
  aiText: string;
}

interface DiffOp {
  type: "equal" | "del" | "add";
  text: string;
}

function computeWordDiff(a: string, b: string): DiffOp[] {
  const aTokens = a.includes("\n") || b.includes("\n") ? a.split(/(\n)/) : a.split(/(\s+)/);
  const bTokens = a.includes("\n") || b.includes("\n") ? b.split(/(\n)/) : b.split(/(\s+)/);

  // LCS matrix capped to avoid lag on giant strings.
  if (aTokens.length * bTokens.length > 25000) {
    return [
      { type: "del", text: a },
      { type: "add", text: b },
    ];
  }

  const m = aTokens.length;
  const n = bTokens.length;
  const dp: Int32Array[] = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      if (aTokens[i] === bTokens[j]) {
        dp[i][j] = dp[i + 1][j + 1] + 1;
      } else {
        dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
  }

  const ops: DiffOp[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (aTokens[i] === bTokens[j]) {
      ops.push({ type: "equal", text: aTokens[i] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      ops.push({ type: "del", text: aTokens[i] });
      i++;
    } else {
      ops.push({ type: "add", text: bTokens[j] });
      j++;
    }
  }
  while (i < m) ops.push({ type: "del", text: aTokens[i++] });
  while (j < n) ops.push({ type: "add", text: bTokens[j++] });
  return ops;
}

export function DiffView({ mtlText, aiText }: DiffViewProps) {
  if (!mtlText && !aiText) {
    return (
      <span className="text-[var(--muted)]">
        No translation yet. Run Google Translate in the AI &amp; MCP tab.
      </span>
    );
  }
  if (!aiText) {
    return (
      <div className="whitespace-pre-wrap break-words">
        <span className="mb-1 block text-xs text-[var(--muted)]">No AI edit yet. Current MT:</span>
        {mtlText}
      </div>
    );
  }
  if (mtlText === aiText) {
    return (
      <div className="whitespace-pre-wrap break-words">
        <span className="mb-1 block text-xs text-[var(--muted)]">Unchanged from MT:</span>
        {aiText}
      </div>
    );
  }

  const ops = computeWordDiff(mtlText, aiText);
  return (
    <div className="whitespace-pre-wrap break-words">
      {ops.map((op, idx) => {
        if (op.type === "del") {
          return (
            <span
              key={idx}
              className="rounded-sm bg-[var(--diff-del-bg)] px-0.5 text-[var(--semantic-err)] line-through"
            >
              {op.text}
            </span>
          );
        }
        if (op.type === "add") {
          return (
            <span
              key={idx}
              className="rounded-sm bg-[var(--diff-add-bg)] px-0.5 text-[var(--semantic-ok)]"
            >
              {op.text}
            </span>
          );
        }
        return <span key={idx}>{op.text}</span>;
      })}
    </div>
  );
}
