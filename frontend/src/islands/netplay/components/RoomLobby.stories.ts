import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import type { LobbySeat } from "@/islands/netplay/composables/useOnlinePlay";
import RoomLobby from "./RoomLobby.vue";

const ana: LobbySeat = {
  id: "ana",
  name: "Ana",
  isSelf: true,
  isHost: true,
  mismatch: null,
  path: "silent",
  ping: null,
};
const bo: LobbySeat = {
  id: "bo",
  name: "Bo",
  isSelf: false,
  isHost: false,
  mismatch: null,
  path: "direct",
  ping: 24,
};

const meta: Meta<typeof RoomLobby> = {
  title: "Netplay/RoomLobby",
  component: RoomLobby,
  args: {
    seats: [ana, bo],
    link: false,
    isHost: true,
    isReady: true,
    canReady: true,
    canStart: true,
    progress: null,
    stateIgnored: false,
    onStart: fn(),
    onToggleReady: fn(),
    onLeave: fn(),
  },
};

export default meta;
type Story = StoryObj<typeof RoomLobby>;

export const HostCanStart: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Start the game" }),
    );
    await expect(args.onStart).toHaveBeenCalledOnce();
  },
};

export const HostAlone: Story = {
  args: { seats: [ana], canStart: false, stateIgnored: true },
};

export const GuestReadiesUp: Story = {
  args: {
    seats: [
      { ...ana, isSelf: false, path: "relay", ping: 61 },
      { ...bo, isSelf: true, mismatch: "unready" },
    ],
    isHost: false,
    isReady: false,
    canStart: false,
  },
  play: async ({ args, canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Ready" }),
    );
    await expect(args.onToggleReady).toHaveBeenCalledOnce();
  },
};

export const DifferentGame: Story = {
  args: { seats: [ana, { ...bo, mismatch: "game" }], canStart: false },
};

export const LinkDownloading: Story = {
  args: {
    seats: [ana, { ...bo, mismatch: "loading" }],
    link: true,
    canStart: false,
    progress: 0.4,
  },
};
