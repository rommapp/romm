import { zipSync } from "fflate";
import { describe, expect, it } from "vitest";
import { readStory, storyFileIds } from "@/utils/parchmentStory";
import { detailedRomFixture, romFileFixture } from "@/utils/rom.fixtures";

function text(value: string): Uint8Array {
  return Uint8Array.from(value, (char) => char.charCodeAt(0));
}

const ZCODE = new Uint8Array([3, 0, 0, 88]);

describe("readStory", () => {
  it.each([
    ["zork1.z3", ZCODE, "story.z5"],
    ["ZORK1.DAT", ZCODE, "story.z5"],
    ["advent.ulx", text("Glul\0\0"), "story.ulx"],
    ["game.gblorb", text("FORM\0\0\0\0IFRS"), "story.blorb"],
    ["aayela.gam", text("TADS2 bin\n\r\x1a"), "story.gam"],
    ["game.t3", text("T3-image\r\n\x1a"), "story.t3"],
    // Its first byte is a valid Z-code version, so the name decides.
    ["colossal.HEX", new Uint8Array([3, 1, 4]), "story.hex"],
  ])("names %s for its interpreter", (name, bytes, fileName) => {
    expect(readStory(name, bytes)).toEqual({ fileName, bytes });
  });

  it.each([
    ["manual.pdf", text("%PDF-1.4")],
    ["empty.z5", new Uint8Array()],
  ])("finds no story in %s", (name, bytes) => {
    expect(readStory(name, bytes)).toBeNull();
  });

  it("unpacks the story from a zip", () => {
    const zip = zipSync({
      "readme.txt": text("hello"),
      "fake.z5": text("not a story"),
      "game/zork1.z3": ZCODE,
    });

    expect(readStory("zork1.zip", zip)).toEqual({
      fileName: "story.z5",
      bytes: ZCODE,
    });
  });

  it("skips a zip entry that would unpack to an enormous file", () => {
    const zip = zipSync({ "bomb.z3": ZCODE });
    // The unpacked size in the central directory, which starts with PK\x01\x02.
    const directory = zip.findIndex(
      (byte, index) =>
        byte === 0x50 && zip[index + 1] === 0x4b && zip[index + 2] === 1,
    );
    new DataView(zip.buffer, zip.byteOffset).setUint32(
      directory + 24,
      300 * 1024 * 1024,
      true,
    );

    expect(readStory("bomb.zip", zip)).toBeNull();
  });

  it("finds no story in a zip without one", () => {
    const zip = zipSync({ "readme.txt": text("hello") });

    expect(readStory("docs.zip", zip)).toBeNull();
  });
});

describe("storyFileIds", () => {
  it("picks the first story that is on disk at the top level", () => {
    const rom = detailedRomFixture({
      files: [
        romFileFixture({ id: 1, file_name: "manual.pdf", is_top_level: true }),
        romFileFixture({
          id: 2,
          file_name: "old.z5",
          missing_from_fs: true,
          is_top_level: true,
        }),
        romFileFixture({ id: 3, file_name: "extra.z5", is_top_level: false }),
        romFileFixture({
          id: 4,
          file_name: "Story.GBLORB",
          is_top_level: true,
        }),
      ],
    });

    expect(storyFileIds(rom)).toEqual([4]);
  });

  it("leaves a zip to be fetched as it is", () => {
    const rom = detailedRomFixture({
      files: [
        romFileFixture({ id: 1, file_name: "zork1.zip", is_top_level: true }),
      ],
    });

    expect(storyFileIds(rom)).toEqual([]);
  });
});
