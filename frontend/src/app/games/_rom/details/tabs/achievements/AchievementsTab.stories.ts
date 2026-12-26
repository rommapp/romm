import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, userEvent, within } from "storybook/test";
import type { AchievementRow } from "@/app/games/_rom/details/tabs/achievements/achievements";
import AchievementsTab, { type AchievementSource } from "./AchievementsTab.vue";

const ICON = "/assets/isotipo.svg";

function row(overrides: Partial<AchievementRow> & { key: string }) {
  return {
    title: "",
    description: null,
    icon: ICON,
    earned: false,
    hardcore: false,
    unlockedAt: null,
    hidden: false,
    points: null,
    type: null,
    globalPercent: null,
    ...overrides,
  } satisfies AchievementRow;
}

const steam: AchievementSource = {
  id: "steam",
  name: "Steam",
  rows: [
    row({
      key: "steam:FIRST_STEPS",
      title: "First Steps",
      description: "Finish the tutorial.",
      earned: true,
      unlockedAt: 1733011200,
      globalPercent: 87.4,
    }),
    row({
      key: "steam:CARTOGRAPHER",
      title: "Cartographer",
      description: "Reveal every region of the map.",
      earned: true,
      unlockedAt: 1733616000,
      globalPercent: 9.2,
    }),
    row({
      key: "steam:NO_HIT",
      title: "Untouchable",
      description: "Beat any boss without taking damage.",
      globalPercent: 3.1,
    }),
    row({
      key: "steam:ENDING",
      title: "The Real Ending",
      description: "Spoiler text Steam keeps hidden.",
      hidden: true,
      globalPercent: 0.4,
    }),
  ],
};

const retroAchievements: AchievementSource = {
  id: "retroachievements",
  name: "RetroAchievements",
  rows: [
    row({
      key: "ra:1",
      title: "Warming Up",
      description: "Clear the first stage.",
      earned: true,
      hardcore: true,
      points: 5,
      type: "progression",
    }),
    row({
      key: "ra:3",
      title: "Second Wind",
      description: "Clear the second stage.",
      earned: true,
      points: 10,
      type: "progression",
    }),
    row({
      key: "ra:2",
      title: "Collector",
      description: "Find every hidden coin.",
      points: 25,
      type: "missable",
    }),
  ],
};

const meta: Meta<typeof AchievementsTab> = {
  title: "GameDetails/AchievementsTab",
  component: AchievementsTab,
};

export default meta;
type Story = StoryObj<typeof meta>;

export const Steam: Story = { args: { sources: [steam] } };

export const BothProviders: Story = {
  args: { sources: [retroAchievements, steam] },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Warming Up")).toBeVisible();

    await userEvent.click(canvas.getByRole("button", { name: "Steam" }));

    await expect(canvas.getByText("Cartographer")).toBeVisible();
    await expect(canvas.queryByText("Warming Up")).toBeNull();
  },
};
