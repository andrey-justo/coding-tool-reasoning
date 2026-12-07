import { build } from "esbuild";
import { createHash } from "node:crypto";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const root = path.dirname(fileURLToPath(import.meta.url));
const assets = path.join(root, "assets");
await mkdir(assets, { recursive: true });
await build({
  absWorkingDir: root,
  entryPoints: ["src/main.tsx"],
  bundle: true,
  minify: true,
  format: "iife",
  target: "es2022",
  outfile: path.join(assets, "dashboard.js"),
  define: { "process.env.NODE_ENV": '"production"' },
  legalComments: "eof",
});
const licenses = await Promise.all(["react", "react-dom", "scheduler"].map(async name =>
  `${name}\n${await readFile(path.join(root, "node_modules", name, "LICENSE"), "utf8")}`
));
await writeFile(path.join(assets, "THIRD_PARTY_LICENSES.txt"), licenses.join("\n\n"));
const files = [
  "package.json", "package-lock.json", "tsconfig.json", "build.mjs",
  "src/main.tsx", "src/metrics.ts", "src/types.ts", "src/assets.d.ts", "src/styles.css",
];
const hashes = {};
for (const name of files) {
  hashes[name] = createHash("sha256").update(await readFile(path.join(root, name))).digest("hex");
}
for (const name of ["dashboard.js", "dashboard.css", "THIRD_PARTY_LICENSES.txt"]) {
  hashes[`assets/${name}`] = createHash("sha256").update(await readFile(path.join(assets, name))).digest("hex");
}
await writeFile(path.join(assets, "build.json"), JSON.stringify({ sha256: hashes }, null, 2) + "\n");
console.log("Built offline React dashboard assets.");
