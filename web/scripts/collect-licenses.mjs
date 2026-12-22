import { existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const web = fileURLToPath(new URL("../", import.meta.url));
const packages = JSON.parse(readFileSync(resolve(web, "package-lock.json"), "utf8")).packages;
const notices = ["GroupChat frontend dependencies and their license notices.\n"];

for (const [location, info] of Object.entries(packages)) {
  if (!location || info.dev) continue;
  const directory = resolve(web, location);
  if (info.optional && !existsSync(directory)) continue;
  const metadata = JSON.parse(readFileSync(resolve(directory, "package.json"), "utf8"));
  const files = readdirSync(directory).filter(name => /^(licen[sc]e|copying|notice)(\.|$)/i.test(name));
  const heading = `${metadata.name} ${metadata.version} (${metadata.license || "see notice"})`;
  notices.push(`\n${"=".repeat(72)}\n${heading}\n`);
  if (metadata.name === "@lobehub/icons-static-svg" && !files.length) {
    // The npm package omits LICENSE; its README identifies LobeHub's MIT notice.
    const mit = readFileSync(resolve(web, "../LICENSE"), "utf8");
    notices.push(mit.replace("Copyright (c) 2026 GroupChat contributors", "Copyright (c) 2023 LobeHub"));
    continue;
  }
  if (!files.length) throw new Error(`Missing license notice for ${metadata.name}`);
  for (const file of files.sort()) notices.push(readFileSync(resolve(directory, file), "utf8"));
}

writeFileSync(resolve(web, "../server/static/THIRD_PARTY_NOTICES.txt"), notices.join("\n"), "utf8");
