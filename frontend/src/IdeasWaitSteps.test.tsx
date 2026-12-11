import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { IdeasWaitSteps } from "./IdeasWaitSteps";
import { type IdeasWait, ideasWaitOf } from "./api";

afterEach(cleanup);

const START: IdeasWait = {
  page: { state: "active", site: "shop.example", name: "" },
  text: { state: "waiting", facts: [] },
  photos: { state: "waiting", on_page: null, picked: null, shown: [] },
  ideas: { state: "waiting" },
  card: null,
};

function draw(wait: IdeasWait, secondsAgo = 12) {
  render(
    <IdeasWaitSteps wait={wait} since={new Date(Date.now() - secondsAgo * 1000).toISOString()} />,
  );
  return screen.getByRole("group", { name: "The agent's turn" });
}

function step(box: HTMLElement, title: string): HTMLElement {
  const item = within(box).getByText(title).closest("li");
  if (!item) throw new Error(`no step ${title}`);
  return item;
}

const states = (box: HTMLElement) =>
  [...within(box).getAllByRole("list")[0].children].map(
    (item) => (item as HTMLElement).dataset.state,
  );

test("at the start only the page step works, and shows only the site", () => {
  const box = draw(START);

  expect(states(box)).toEqual(["active", "waiting", "waiting", "waiting"]);
  expect(step(box, "Opening your page").textContent).toBe("Opening your pageshop.example");
  expect(step(box, "Reading what it says").textContent).toBe("Reading what it says");
  expect(step(box, "Picking your photos").textContent).toBe("Picking your photos");
  expect(step(box, "Writing three ideas").textContent).toBe("Writing three ideas");
  expect(within(box).getByRole("timer").textContent).toBe("0:12");
  expect(within(box).queryByRole("img")).toBeNull();
  expect(box.textContent).not.toContain("minutes");
});

test("once the page is open it shows the page's name and site, and reading and photos start", () => {
  const box = draw({
    ...START,
    page: { state: "done", site: "shop.example", name: "Gold Ridged Stud Earrings" },
    text: { state: "active", facts: [] },
    photos: { ...START.photos, state: "active" },
  });

  expect(states(box)).toEqual(["done", "active", "active", "waiting"]);
  const page = step(box, "Opening your page");
  expect(within(page).getByText("Gold Ridged Stud Earrings").tagName).toBe("STRONG");
  expect(page.textContent).toBe("Opening your pageGold Ridged Stud Earrings · shop.example");
  expect(step(box, "Reading what it says").textContent).toBe(
    "Reading what it saysName, price, description and reviews",
  );
  expect(step(box, "Picking your photos").textContent).toBe(
    "Picking your photosLooking through the page",
  );
});

test("a page with no name shows its site alone once open", () => {
  const box = draw({ ...START, page: { state: "done", site: "shop.example", name: "" } });

  expect(step(box, "Opening your page").textContent).toBe("Opening your pageshop.example");
});

test("facts show as chips as they arrive, even after reading is done", () => {
  const box = draw({
    ...START,
    page: { state: "done", site: "shop.example", name: "Studs" },
    text: { state: "done", facts: ["4.8 stars", "37 reviews read"] },
    photos: { ...START.photos, state: "active", on_page: 14 },
  });

  const reading = step(box, "Reading what it says");
  expect(
    within(reading)
      .getAllByRole("listitem")
      .map((chip) => chip.textContent),
  ).toEqual(["4.8 stars", "37 reviews read"]);
  expect(reading.textContent).not.toContain("Name, price");
  expect(step(box, "Picking your photos").textContent).toBe(
    "Picking your photos14 photos on the page",
  );
});

test("reading done with no facts shows no chips and no made-up line", () => {
  const box = draw({
    ...START,
    page: { state: "done", site: "shop.example", name: "Studs" },
    text: { state: "done", facts: [] },
  });

  expect(step(box, "Reading what it says").textContent).toBe("Reading what it says");
});

test("picked photos pop in with a sweep until noted, then a tick", () => {
  const box = draw({
    ...START,
    page: { state: "done", site: "shop.example", name: "Studs" },
    text: { state: "done", facts: [] },
    photos: {
      state: "active",
      on_page: 14,
      picked: 3,
      shown: [
        { url: "/media/a-small.jpg", noted: true },
        { url: "/media/b-small.jpg", noted: false },
      ],
    },
  });

  const photos = step(box, "Picking your photos");
  expect(within(photos).getByText("3").tagName).toBe("B");
  expect(photos.textContent).toContain("Picked 3 of 14");
  const pictures = within(photos).getAllByRole("img");
  expect(pictures.map((picture) => picture.getAttribute("src"))).toEqual([
    "/media/a-small.jpg",
    "/media/b-small.jpg",
  ]);
  const frames = pictures.map((picture) => picture.parentElement as HTMLElement);
  expect(frames.map((frame) => frame.dataset.noted)).toEqual(["true", "false"]);
  expect(frames[0].querySelector(".ideas-wait-photo-tick")).not.toBeNull();
  expect(frames[1].querySelector(".ideas-wait-photo-tick")).toBeNull();
});

test("several photos in one answer pop in one after another", () => {
  const box = draw({
    ...START,
    photos: {
      state: "active",
      on_page: null,
      picked: 3,
      shown: [
        { url: "/a.jpg", noted: false },
        { url: "/b.jpg", noted: false },
        { url: "/c.jpg", noted: false },
      ],
    },
  });

  const photos = step(box, "Picking your photos");
  expect(photos.textContent).toContain("Picked 3 photos");
  expect(photos.textContent).not.toContain(" of ");
  const delays = within(photos)
    .getAllByRole("img")
    .map((picture) => (picture.parentElement as HTMLElement).style.animationDelay);
  expect(delays).toEqual(["0s", "0.3s", "0.6s"]);
});

test("photos that arrive later start their own run of delays", () => {
  const first: IdeasWait = {
    ...START,
    photos: { state: "active", on_page: 5, picked: 3, shown: [{ url: "/a.jpg", noted: false }] },
  };
  const { rerender } = render(<IdeasWaitSteps wait={first} since={null} />);
  rerender(
    <IdeasWaitSteps
      wait={{
        ...first,
        photos: {
          ...first.photos,
          shown: [
            { url: "/a.jpg", noted: true },
            { url: "/b.jpg", noted: false },
            { url: "/c.jpg", noted: false },
          ],
        },
      }}
      since={null}
    />,
  );

  const delays = screen
    .getAllByRole("img")
    .map((picture) => (picture.parentElement as HTMLElement).style.animationDelay);
  expect(delays).toEqual(["0s", "0s", "0.3s"]);
  expect(screen.queryByRole("timer")).toBeNull();
});

test("one photo on the page reads in the singular", () => {
  const box = draw({ ...START, photos: { ...START.photos, state: "active", on_page: 1 } });

  expect(step(box, "Picking your photos").textContent).toBe(
    "Picking your photos1 photo on the page",
  );
});

test("writing the ideas shows its soft line only while it runs", () => {
  const box = draw({
    page: { state: "done", site: "shop.example", name: "Studs" },
    text: { state: "done", facts: ["4.8 stars"] },
    photos: {
      state: "done",
      on_page: 14,
      picked: 1,
      shown: [{ url: "/a.jpg", noted: true }],
    },
    ideas: { state: "active" },
    card: null,
  });

  expect(states(box)).toEqual(["done", "done", "done", "active"]);
  expect(step(box, "Writing three ideas").textContent).toBe(
    "Writing three ideasFrom your page and your photos",
  );
  expect(within(box).queryByText(LATE)).toBeNull();
});

const LATE = "Taking a bit longer than usual. Still working.";

test("past 2:30 a small late line shows under the steps", () => {
  const box = draw({ ...START, ideas: { state: "active" } }, 151);

  const late = within(box).getByText(LATE);
  const list = within(box).getAllByRole("list")[0];
  expect(list.compareDocumentPosition(late) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test("an answer of another shape is not taken as the wait", () => {
  expect(ideasWaitOf([])).toBeNull();
  expect(ideasWaitOf(null)).toBeNull();
  expect(ideasWaitOf({ page: { state: "active" } })).toBeNull();
  expect(ideasWaitOf({ ...START, ideas: { state: "late" } })).toBeNull();
  expect(ideasWaitOf(START)).toEqual(START);
});
