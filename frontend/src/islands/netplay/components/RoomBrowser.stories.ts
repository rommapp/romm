import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import type { RoomsResponse } from "@/__generated__";
import RoomBrowser from "./RoomBrowser.vue";

const room = (fields: Partial<RoomsResponse>): RoomsResponse => ({
  room_name: "Ana's room",
  current: 1,
  max: 2,
  player_name: "Ana",
  hasPassword: false,
  core: "fceumm",
  link: false,
  ...fields,
});

const meta: Meta<typeof RoomBrowser> = {
  title: "Netplay/RoomBrowser",
  component: RoomBrowser,
  args: {
    rooms: {},
    loading: false,
    defaultName: "Bo's room",
    solo: true,
    maxPlayers: 4,
    link: false,
    onJoin: fn(),
    onCreate: fn(),
    onRefresh: fn(),
  },
};

export default meta;
type Story = StoryObj<typeof RoomBrowser>;

export const Empty: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Create a room" }),
    );
    await expect(args.onCreate).toHaveBeenCalledWith({
      name: "Bo's room",
      password: "",
      maxPlayers: 2,
      link: false,
    });
  },
};

export const TwoPorts: Story = {
  args: { maxPlayers: 2 },
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).queryByRole("radio")).toBeNull();
  },
};

export const Rooms: Story = {
  args: {
    rooms: {
      open: room({}),
      full: room({ room_name: "Full house", current: 4, max: 4 }),
      cable: room({ room_name: "Trading", link: true, core: "gambatte_link" }),
    },
    link: true,
  },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "Join Full house" }),
    ).toBeDisabled();
    await userEvent.click(
      canvas.getByRole("button", { name: "Join Ana's room" }),
    );
    await expect(args.onJoin).toHaveBeenCalledWith("open");
  },
};

export const Locked: Story = {
  args: { rooms: { locked: room({ hasPassword: true }) } },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const join = canvas.getByRole("button", { name: "Join Ana's room" });
    await userEvent.click(join);
    await expect(args.onJoin).not.toHaveBeenCalled();
    await userEvent.type(canvas.getByLabelText("Password"), "sofa");
    await userEvent.click(join);
    await expect(args.onJoin).toHaveBeenCalledWith("locked", "sofa");
  },
};
