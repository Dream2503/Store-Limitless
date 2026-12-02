import Prism from "prismjs";
import "prismjs/components/prism-python.js";
import "prismjs/components/prism-java.js";
import "prismjs/components/prism-typescript.js";
import "prismjs/components/prism-jsx.js";
import "prismjs/components/prism-tsx.js";
import "prismjs/components/prism-c.js";
import "prismjs/components/prism-cpp.js";
import "prismjs/components/prism-csharp.js";
import "prismjs/components/prism-kotlin.js";
import "prismjs/components/prism-go.js";
import "prismjs/components/prism-rust.js";
import "prismjs/components/prism-swift.js";
import "prismjs/components/prism-ruby.js";
import "prismjs/components/prism-markup-templating.js";
import "prismjs/components/prism-php.js";
import "prismjs/components/prism-bash.js";
import "prismjs/components/prism-sql.js";
import "prismjs/components/prism-json.js";
import "prismjs/components/prism-yaml.js";
import "prismjs/components/prism-toml.js";
import "prismjs/components/prism-ini.js";
import "prismjs/components/prism-scss.js";
import "prismjs/components/prism-sass.js";
import "prismjs/components/prism-r.js";
import "prismjs/components/prism-lua.js";
import "prismjs/components/prism-perl.js";
import "prismjs/components/prism-elixir.js";
import "prismjs/components/prism-erlang.js";
import "prismjs/components/prism-haskell.js";
import "prismjs/components/prism-scala.js";
import "prismjs/components/prism-dart.js";
import "prismjs/components/prism-graphql.js";
import "prismjs/components/prism-protobuf.js";
import "prismjs/components/prism-makefile.js";
import "prismjs/components/prism-cmake.js";
import "prismjs/components/prism-docker.js";
import "prismjs/components/prism-git.js";
import "prismjs/components/prism-diff.js";
import "prismjs/components/prism-properties.js";
import "prismjs/components/prism-groovy.js";
import "prismjs/components/prism-markdown.js";

// We tokenize source ourselves, never let Prism modify React-managed DOM.
Prism.manual = true;

// Only highlight recognized source/config extensions, not arbitrary prose.
const LANGUAGE_GROUPS = [
    ["python", "Python", "py pyw"],
    ["java", "Java", "java"],
    ["javascript", "JavaScript", "js mjs cjs"],
    ["jsx", "JSX", "jsx"],
    ["typescript", "TypeScript", "ts"],
    ["tsx", "TSX", "tsx"],
    ["c", "C", "c h"],
    ["cpp", "C++", "cc cpp cxx hpp hh hxx"],
    ["csharp", "C#", "cs"],
    ["kotlin", "Kotlin", "kt kts"],
    ["go", "Go", "go"],
    ["rust", "Rust", "rs"],
    ["swift", "Swift", "swift"],
    ["ruby", "Ruby", "rb"],
    ["php", "PHP", "php"],
    ["bash", "Shell", "sh bash zsh"],
    ["sql", "SQL", "sql"],
    ["json", "JSON", "json jsonl ipynb"],
    ["yaml", "YAML", "yaml yml"],
    ["toml", "TOML", "toml"],
    ["ini", "INI", "ini cfg conf editorconfig"],
    ["markup", "HTML / XML", "html htm xml vue svelte"],
    ["css", "CSS", "css"],
    ["scss", "SCSS", "scss"],
    ["sass", "Sass", "sass"],
    ["r", "R", "r"],
    ["lua", "Lua", "lua"],
    ["perl", "Perl", "pl pm"],
    ["elixir", "Elixir", "ex exs"],
    ["erlang", "Erlang", "erl hrl"],
    ["haskell", "Haskell", "hs lhs"],
    ["scala", "Scala", "scala sc"],
    ["dart", "Dart", "dart"],
    ["graphql", "GraphQL", "graphql gql"],
    ["protobuf", "Protocol Buffers", "proto"],
    ["makefile", "Makefile", "make makefile mk"],
    ["cmake", "CMake", "cmake"],
    ["docker", "Dockerfile", "dockerfile"],
    ["diff", "Diff", "diff patch"],
    ["properties", "Properties", "properties"],
    ["groovy", "Groovy", "groovy gradle"],
    ["markdown", "Markdown", "md markdown mdown mkd"],
];

const byExtension = new Map(LANGUAGE_GROUPS.flatMap(([id, label, extensions]) =>
    extensions.split(" ").map(extension => [extension, {id, label}])));

export function sourceLanguage(fileName) {
    const name = String(fileName || "").split("/").pop().toLowerCase();
    if (name === "cmakelists.txt") return byExtension.get("cmake");
    if (name.startsWith("dockerfile.")) return byExtension.get("dockerfile");
    return byExtension.get(name.split(".").pop()) || null;
}

// Keep editing responsive and preserve the native plain-text fallback for
// oversized files or unusually complex token streams.
export function tokenizeSource(text, language) {
    if (!language || text.length > 100_000 || !Prism.languages[language.id]) return null;
    try {
        const tokens = Prism.tokenize(text, Prism.languages[language.id]);
        let count = 0;
        const visit = (items, depth = 0) => {
            if (depth > 40) return false;
            for (const item of items) {
                if (++count > 20_000) return false;
                if (typeof item !== "string" && Array.isArray(item.content) &&
                    !visit(item.content, depth + 1)) return false;
            }
            return true;
        };
        return visit(tokens) ? tokens : null;
    } catch {
        return null;
    }
}
