import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const version = (process.argv[2] || "").replace(/^v/, "").trim();
if (!version) {
  console.error("Version argument is required (e.g. node scripts/generate-latest-json.mjs 0.1.0)");
  process.exit(1);
}

const outputPath = process.argv[3] || "latest.json";
const repoOwner = "caya8205-2";
const repoName = "loka-tl";
const releaseBaseUrl = `https://github.com/${repoOwner}/${repoName}/releases/download/v${version}`;

const notes = existsSync("RELEASE_NOTES.md") ? readFileSync("RELEASE_NOTES.md", "utf-8").trim() : "";

function walkFiles(dir) {
  if (!existsSync(dir)) return [];
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...walkFiles(full));
    } else if (entry.isFile()) {
      out.push({ name: entry.name, full });
    }
  }
  return out;
}

function findSigned(dirs, artifactPredicate) {
  for (const dir of dirs) {
    const files = walkFiles(dir);
    for (const file of files) {
      if (!artifactPredicate(file.name)) continue;
      const sig = files.find((f) => f.name === `${file.name}.sig`);
      if (sig) {
        return {
          name: file.name,
          signature: readFileSync(sig.full, "utf-8").trim(),
        };
      }
    }
  }
  return null;
}

const platforms = {};

const winMatch =
  findSigned(["dist/windows", join("desktop", "src-tauri", "target", "release", "bundle", "nsis")], (n) =>
    n.endsWith(".nsis.zip")
  ) ||
  findSigned(["dist/windows", join("desktop", "src-tauri", "target", "release", "bundle", "nsis")], (n) =>
    n.endsWith("-setup.exe") || n.endsWith(".exe")
  );

if (winMatch) {
  platforms["windows-x86_64"] = {
    signature: winMatch.signature,
    url: `${releaseBaseUrl}/${winMatch.name}`,
  };
  console.log(`Found Windows updater artifact: ${winMatch.name}`);
}

const linMatch =
  findSigned(["dist/linux", join("desktop", "src-tauri", "target", "release", "bundle", "appimage")], (n) =>
    n.toLowerCase().endsWith(".appimage.tar.gz")
  ) ||
  findSigned(["dist/linux", join("desktop", "src-tauri", "target", "release", "bundle", "appimage")], (n) =>
    n.toLowerCase().endsWith(".appimage")
  );

if (linMatch) {
  platforms["linux-x86_64"] = {
    signature: linMatch.signature,
    url: `${releaseBaseUrl}/${linMatch.name}`,
  };
  console.log(`Found Linux updater artifact: ${linMatch.name}`);
}

const latestJson = {
  version: `v${version}`,
  notes,
  pub_date: new Date().toISOString(),
  platforms,
};

writeFileSync(outputPath, JSON.stringify(latestJson, null, 2), "utf-8");
console.log(`Generated ${outputPath} for v${version} with platforms: ${Object.keys(platforms).join(", ") || "none"}`);
