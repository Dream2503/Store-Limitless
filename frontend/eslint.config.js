import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import {defineConfig, globalIgnores} from "eslint/config";

export default defineConfig([
    // Generated production output, dependency trees, and caches are not source code.
    globalIgnores([
        "dist/**",
        ".vercel/**",
        "**/.vercel/**",
        "node_modules/**",
        "**/node_modules/**",
        "coverage/**",
    ]),
    {
        files: ["**/*.{js,jsx}"],
        extends: [
            js.configs.recommended,
            reactRefresh.configs.vite,
        ],
        plugins: {
            "react-hooks": reactHooks,
        },
        languageOptions: {
            ecmaVersion: 2020,
            globals: globals.browser,
            parserOptions: {
                ecmaVersion: "latest",
                ecmaFeatures: {jsx: true},
                sourceType: "module",
            },
        },
        rules: {
            // Keep the two core Hooks correctness checks. The React Compiler
            // diagnostics in newer plugin releases are opt-in for this legacy
            // codebase until those components are migrated to satisfy them.
            "react-hooks/rules-of-hooks": "error",
            "react-hooks/exhaustive-deps": "warn",
            "no-unused-vars": ["error", {varsIgnorePattern: "^[A-Z_]"}],
        },
    },
]);
