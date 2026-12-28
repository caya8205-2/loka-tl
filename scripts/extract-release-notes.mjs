import { existsSync, readFileSync, writeFileSync } from "node:fs";

const version = (process.argv[2] || "").replace(/^v/, "").trim();
const outputPath = process.argv[3] || "RELEASE_NOTES.md";
const changelogPath = process.argv[4] || "CHANGELOG.md";

if (!version || !existsSync(changelogPath)) {
  writeFileSync(outputPath, "", "utf-8");
  process.exit(0);
}

const content = readFileSync(changelogPath, "utf-8").replace(/\r\n/g, "\n");
const escaped = version.replace(/\./g, "\\.");
const regex = new RegExp(`##\\s+v?${escaped}[^\\n]*\\n([\\s\\S]*?)(?=\\n##\\s+v|$)`, "i");
const match = content.match(regex);

if (match && match[1].trim()) {
  writeFileSync(outputPath, match[1].trim() + "\n", "utf-8");
  console.log(`Extracted release notes for v${version} -> ${outputPath}`);
} else {
  console.warn(`No changelog section found for v${version}`);
  writeFileSync(outputPath, "", "utf-8");
}
