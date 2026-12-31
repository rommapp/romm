import { mount } from "@vue/test-utils";
import {
  afterEach,
  beforeAll,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { nextTick } from "vue";
import { useInputModality } from "@/lib/composables/useInputModality";
import {
  type EscapableEntry,
  popEscapable,
  pushEscapable,
} from "@/lib/ui/overlays/RDialog/escapeStack";
import RDateField from "./RDateField.vue";

// Runs in a timezone west of UTC on purpose: the picker emits UTC midnight,
// so any local-time getter left in the calendar reads back as the previous
// day and every cell in the grid shifts by one. See rommapp/romm#4321.
process.env.TZ = "America/New_York";

// The calendar teleports to <body>, so a wrapper left mounted by a failing
// assertion would leak its panel into the next test's queries.
async function openPicker(props: Record<string, unknown> = {}) {
  const wrapper = mount(RDateField, {
    props: { modelValue: Date.UTC(2024, 2, 15), ...props },
    attachTo: document.body,
  });
  await wrapper.get("input").trigger("click");
  await wrapper.vm.$nextTick();
  return wrapper;
}

function dayCell(day: number) {
  return document.querySelector<HTMLButtonElement>(
    `.r-date-cal__day[data-day-key="2024-2-${day}"]`,
  );
}

function focusedKey() {
  return document
    .querySelector('.r-date-cal__day[tabindex="0"]')
    ?.getAttribute("data-day-key");
}

describe("RDateField", () => {
  beforeAll(() => {
    // Guard the guard: without a west-of-UTC offset these tests pass either way.
    expect(new Date().getTimezoneOffset()).toBeGreaterThan(0);
  });

  it("shows the selected day, not the one before it", () => {
    const wrapper = mount(RDateField, {
      props: { modelValue: Date.UTC(2024, 2, 15) },
    });
    expect(wrapper.get("input").element.value).toBe("Mar 15, 2024");
  });

  it("does not let displayFormat move the label off UTC", () => {
    const wrapper = mount(RDateField, {
      props: {
        modelValue: Date.UTC(2024, 2, 15),
        displayFormat: { dateStyle: "medium", timeZone: "America/New_York" },
      },
    });
    expect(wrapper.get("input").element.value).toBe("Mar 15, 2024");
  });

  it("opens on the month of the selected value", async () => {
    await openPicker();
    expect(document.querySelector(".r-date-cal__title")?.textContent).toContain(
      "March",
    );
    expect(dayCell(15)?.classList).toContain("r-date-cal__day--selected");
  });

  it("lines the grid up under the weekday header", async () => {
    await openPicker();
    const headers = Array.from(
      document.querySelectorAll(".r-date-cal__weekday"),
      (n) => n.textContent?.trim(),
    );
    expect(headers[0]).toBe("Mon");

    // firstDayOfWeek defaults to Monday and March 2024 opens on a Friday, so
    // the grid leads with Mon 26 Feb.
    const first = document.querySelector(".r-date-cal__day");
    expect(first?.getAttribute("data-day-key")).toBe("2024-1-26");
  });

  it("emits the day that was clicked", async () => {
    const wrapper = await openPicker();
    const cell = dayCell(22);
    expect(cell?.textContent?.trim()).toBe("22");

    cell?.click();
    await wrapper.vm.$nextTick();

    const picked = wrapper.emitted("update:modelValue")?.[0]?.[0] as Date;
    expect(picked.getTime()).toBe(Date.UTC(2024, 2, 22));
  });

  it("walks one day per arrow key", async () => {
    const wrapper = await openPicker();
    expect(focusedKey()).toBe("2024-2-15");

    const panel = document.querySelector(".r-date-cal") as HTMLElement;
    for (const key of ["ArrowRight", "ArrowDown"]) {
      panel.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
      await wrapper.vm.$nextTick();
    }
    expect(focusedKey()).toBe("2024-2-23");
  });

  it("asks for a visible focus ring on the day it opens on and moves to", async () => {
    const { setModality } = useInputModality();
    setModality("key");
    onTestFinished(() => setModality("mouse"));
    const focus = vi.spyOn(HTMLElement.prototype, "focus");
    const wrapper = await openPicker();
    const panel = document.querySelector(".r-date-cal") as HTMLElement;
    panel.dispatchEvent(
      new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }),
    );
    await wrapper.vm.$nextTick();

    for (const day of [15, 16]) {
      const call = focus.mock.contexts.indexOf(dayCell(day)!);
      expect(call).toBeGreaterThanOrEqual(0);
      expect(focus.mock.calls[call]?.[0]).toEqual(
        expect.objectContaining({ focusVisible: true }),
      );
    }
  });

  async function press(key: string, init: KeyboardEventInit = {}) {
    document
      .querySelector(".r-date-cal")!
      .dispatchEvent(
        new KeyboardEvent("keydown", { key, bubbles: true, ...init }),
      );
    await nextTick();
    await nextTick();
  }

  it("moves the cursor and focus a month or a year on PageDown and PageUp", async () => {
    await openPicker();

    await press("PageDown");
    expect(focusedKey()).toBe("2024-3-15");
    expect(document.activeElement?.getAttribute("data-day-key")).toBe(
      "2024-3-15",
    );

    await press("PageUp", { shiftKey: true });
    expect(focusedKey()).toBe("2023-3-15");
  });

  it("keeps the day of month on PageDown, capped at the month's end", async () => {
    await openPicker({ modelValue: Date.UTC(2024, 0, 31) });

    await press("PageDown");

    expect(focusedKey()).toBe("2024-1-29");
  });

  it("stops the cursor at max instead of stepping onto a disabled day", async () => {
    await openPicker({
      modelValue: Date.UTC(2024, 2, 15),
      max: Date.UTC(2024, 2, 16),
    });

    await press("ArrowRight");
    await press("ArrowRight");
    await press("PageDown");

    expect(focusedKey()).toBe("2024-2-16");
    expect(document.activeElement?.getAttribute("data-day-key")).toBe(
      "2024-2-16",
    );
  });

  it("stops the cursor at min on PageUp", async () => {
    await openPicker({
      modelValue: Date.UTC(2024, 2, 15),
      min: Date.UTC(2024, 2, 10),
    });

    await press("PageUp");

    expect(focusedKey()).toBe("2024-2-10");
  });

  it("keeps the label and the emitted value on the same day", async () => {
    const wrapper = await openPicker();
    dayCell(1)?.click();
    await wrapper.vm.$nextTick();

    const picked = wrapper.emitted("update:modelValue")?.[0]?.[0] as Date;
    await wrapper.setProps({ modelValue: picked });
    expect(wrapper.get("input").element.value).toBe("Mar 1, 2024");
  });
  // ARIA 1.2 puts the combobox role on the focusable element.
  it("wires the combobox role onto the input, not the wrapper", async () => {
    const wrapper = mount(RDateField, {
      props: { modelValue: Date.UTC(2024, 2, 15) },
      attachTo: document.body,
    });
    const input = wrapper.get("input");

    expect(input.attributes("role")).toBe("combobox");
    expect(input.attributes("aria-haspopup")).toBe("dialog");
    expect(input.attributes("aria-expanded")).toBe("false");
    expect(wrapper.get(".r-date-field").attributes("role")).toBeUndefined();
    // Closed, the panel is unmounted, so nothing may point at it.
    expect(input.attributes("aria-controls")).toBeUndefined();

    await input.trigger("click");
    await wrapper.vm.$nextTick();

    expect(input.attributes("aria-expanded")).toBe("true");
    const panelId = input.attributes("aria-controls");
    expect(panelId).toBeTruthy();
    expect(document.getElementById(panelId as string)).toHaveProperty(
      "role",
      "dialog",
    );
  });
});

describe("RDateField inside an overlay", () => {
  const dialog: EscapableEntry = { close: vi.fn(), persistent: false };

  afterEach(() => popEscapable(dialog));

  it("closes the calendar on Escape and refocuses the field, leaving the dialog open", async () => {
    pushEscapable(dialog);
    const wrapper = await openPicker();
    expect(dayCell(15)).not.toBeNull();

    dayCell(15)!.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
    );
    await nextTick();
    await nextTick();

    expect(dayCell(15)).toBeNull();
    expect(dialog.close).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(wrapper.get("input").element);
  });

  it("stays open for a press inside an overlay opened above it", async () => {
    const wrapper = await openPicker();
    expect(document.querySelector(".r-date-cal")).not.toBeNull();

    const nested = document.createElement("div");
    document.body.append(nested);
    const menu: EscapableEntry = {
      close: vi.fn(),
      persistent: false,
      panel: () => nested,
    };
    pushEscapable(menu);

    nested.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    await nextTick();
    expect(document.querySelector(".r-date-cal")).not.toBeNull();

    popEscapable(menu);
    nested.remove();
    document.body.dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true }),
    );
    await nextTick();
    expect(document.querySelector(".r-date-cal")).toBeNull();
    wrapper.unmount();
  });
});

describe("RDateField closed, by arrow key", () => {
  const { setModality } = useInputModality();

  afterEach(() => {
    setModality("mouse");
    document.body.innerHTML = "";
  });

  function pressDown(el: Element): KeyboardEvent {
    const event = new KeyboardEvent("keydown", {
      key: "ArrowDown",
      bubbles: true,
      cancelable: true,
    });
    el.dispatchEvent(event);
    return event;
  }

  it.each([
    ["key", true],
    ["pad", false],
  ] as const)("on %s input, opens: %s", async (modality, opens) => {
    setModality(modality);
    const wrapper = mount(RDateField, {
      props: { modelValue: null },
      attachTo: document.body,
    });
    const field = wrapper.get("input");

    expect(pressDown(field.element).defaultPrevented).toBe(opens);
    await nextTick();

    expect(field.attributes("aria-expanded")).toBe(String(opens));
    wrapper.unmount();
  });
});
