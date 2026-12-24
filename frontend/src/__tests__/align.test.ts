import { describe, expect, it } from "vitest";

import { align, keys } from "@/display/panels/align";

const text =
  "Él soportó el castigo para que nosotros tuviéramos paz, y gracias a sus heridas fuimos sanados (Is. 53:5).";
const target = keys(text);

describe("align", () => {
  it("ignores the greeting before the text", () => {
    expect(align(target, "Buenos días, señor. El texto de hoy está tomado de Isaías, que dice:")).toBe(0);
  });

  it("follows the reading word by word", () => {
    const n = align(target, "Buenos días. El texto de hoy dice: Él soportó el castigo para que");
    expect(target.slice(0, n).join(" ")).toBe("el soporto el castigo para que");
  });

  it("reaches the end when the reference in parentheses is said differently", () => {
    const n = align(target, "Él soportó el castigo para que nosotros tuviéramos paz, y gracias a sus heridas fuimos sanados. Isaías cincuenta y tres cinco.");
    expect(n).toBe(target.indexOf("sanados") + 1);
  });

  it("never jumps far on a single common word", () => {
    expect(align(target, "Él soportó el heridas")).toBe(3);
    expect(align(target, "Él soportó sus heridas fuimos")).toBe(target.indexOf("fuimos") + 1);
  });
});
