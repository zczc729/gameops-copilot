export const MAX_QUESTION_LENGTH = 1000;

export function questionPayload(text: string) {
  // Pydantic uses Rust's Unicode White_Space property. JS trim differs for NEL and BOM.
  const question = text.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, "");
  return { question, length: [...question].length };
}
