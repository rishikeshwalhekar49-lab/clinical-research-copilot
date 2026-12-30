/** Who checked an answer, in the words of the history page and the report. */
export const CHECKED = {
  rules: "privacy rules", rules_and_ai: "privacy rules and AI", rules_ai_down: "privacy rules (the AI was unavailable)",
  rules_ai_limit: "privacy rules (no AI checks were left)",
};
export const sentence = (text) => `${text[0].toUpperCase()}${text.slice(1)}.`;
