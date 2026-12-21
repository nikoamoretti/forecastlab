import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import tseslint from "typescript-eslint";

// Rules chosen for code that is mostly written by AI agents: no escape hatches from the type checker, every tagged
// union handled in full, and hard caps on size and branching so a file cannot quietly grow past what one read can hold.
export default defineConfig([
  ...nextVitals,
  ...tseslint.configs.strictTypeChecked,
  globalIgnores([".next/**", "test-results/**", "playwright-report/**", "next-env.d.ts", "*.config.*"]),
  {
    languageOptions: { parserOptions: { projectService: true, tsconfigRootDir: import.meta.dirname } },
    rules: {
      // The pages load their data in effects; React Compiler is not enabled.
      "react-hooks/set-state-in-effect": "off",
      "@typescript-eslint/switch-exhaustiveness-check": ["error", { considerDefaultExhaustiveForUnions: false, requireDefaultForNonUnion: true }],
      "@typescript-eslint/no-explicit-any": "error",
      "@typescript-eslint/no-non-null-assertion": "error",
      "@typescript-eslint/consistent-type-assertions": ["error", { assertionStyle: "as", objectLiteralTypeAssertions: "never" }],
      "@typescript-eslint/restrict-template-expressions": ["error", { allowNumber: true }],
      "@typescript-eslint/no-confusing-void-expression": "off",
      "@typescript-eslint/no-misused-promises": ["error", { checksVoidReturn: { attributes: false } }],
      "max-lines": ["error", { max: 300, skipBlankLines: true, skipComments: true }],
      "max-depth": ["error", 3],
      "max-params": ["error", 4],
      complexity: ["error", 12],
    },
  },
  // Every `&&` and `?:` in JSX counts as a branch, so a page component scores far higher than its logic warrants.
  // 50 is just above today's largest (48): the pages may shrink, they may not grow.
  { files: ["**/*.tsx"], rules: { complexity: ["error", 50] } },
  // Browser tests are long lists of fixtures and read positions straight off the page.
  { files: ["e2e/**"], rules: { "max-lines": "off", "max-params": "off", "@typescript-eslint/no-non-null-assertion": "off" } },
]);
