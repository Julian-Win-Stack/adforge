import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { OfferBox } from "./OfferBox";

// Julian's note at the top of the offer box (ticket #2114).

afterEach(cleanup);

function box(founderNote: string) {
  const { container } = render(
    <OfferBox
      founderNote={founderNote}
      lines={["First 20 shops:", "One line."]}
      button="Add your card"
      smallPrint=""
      termsUrl="/terms"
    />,
  );
  return container.querySelector(".offer-box") as HTMLElement;
}

test("the note is above the headline, its first line bold and its email a link", () => {
  const drawn = box("Hi, I'm Julian.\nToo much? Email me at hello@shop-help.example. I answer.");

  const first = screen.getByText("Hi, I'm Julian.");
  expect(first.tagName).toBe("STRONG");
  const headline = screen.getByRole("heading", { name: "First 20 shops:" });
  expect(first.compareDocumentPosition(headline)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  const email = screen.getByRole("link", { name: "hello@shop-help.example" });
  expect(email.getAttribute("href")).toBe("mailto:hello@shop-help.example");
  expect(drawn.textContent).toContain("Too much? Email me at hello@shop-help.example. I answer.");
});

test("an empty note draws nothing: the box starts at its headline", () => {
  expect(box(" \n").firstElementChild?.textContent).toBe("First 20 shops:");
});
