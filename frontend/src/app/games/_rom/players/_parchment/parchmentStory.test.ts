import { zipSync } from "fflate";
import { describe, expect, it } from "vitest";
import {
  findStoryFile,
  readStory,
} from "@/app/games/_rom/players/_parchment/parchmentStory";
import { detailedRomFixture, romFileFixture } from "@/app/utils/rom.fixtures";

function text(value: string): Uint8Array {
  return Uint8Array.from(value, (char) => char.charCodeAt(0));
}

const ZCODE = new Uint8Array([3, 0, 0, 88]);

/** A Blorb whose index lists one resource, with its chunk right after. */
function blorb(usage: string, chunk: string): Uint8Array {
  return text(
    `FORM\0\0\0\x24IFRSRIdx\0\0\0\x10\0\0\0\x01${usage}\0\0\0\0\0\0\0\x24${chunk}\0\0\0\0`,
  );
}

/** Overwrite the unpacked sizes that a zip's central directory gives its first entries. */
function claimUnpackedSizes(zip: Uint8Array, sizes: number[]) {
  const view = new DataView(zip.buffer, zip.byteOffset, zip.byteLength);
  let entry = 0;
  for (const size of sizes) {
    while (view.getUint32(entry) !== 0x504b0102) entry++;
    view.setUint32(entry + 24, size, true);
    entry += 4;
  }
}

describe("readStory", () => {
  it.each([
    ["zork1.z3", ZCODE, "story.z5"],
    ["ZORK1.DAT", ZCODE, "story.z5"],
    ["advent.ulx", text("Glul\0\0"), "story.ulx"],
    ["game.gblorb", blorb("Exec", "GLUL"), "story.blorb"],
    ["game.zblorb", blorb("Exec", "ZCOD"), "story.blorb"],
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
    ["pictures.blb", blorb("Pict", "PNG ")],
    ["tads.blorb", blorb("Exec", "TAD3")],
    ["truncated.blb", text("FORM\0\0\0\0IFRS")],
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

  it("passes over a Blorb of pictures for the story beside it", () => {
    const zip = zipSync({
      "zork0.blb": blorb("Pict", "PNG "),
      "zork0.z6": ZCODE,
    });

    expect(readStory("zork0.zip", zip)?.fileName).toBe("story.z5");
  });

  it("skips a zip entry that would unpack to an enormous file", () => {
    const zip = zipSync({ "bomb.z3": ZCODE, "zork1.z3": ZCODE });
    claimUnpackedSizes(zip, [300 * 1024 * 1024]);

    expect(readStory("bomb.zip", zip)?.bytes).toEqual(ZCODE);

    claimUnpackedSizes(zip, [300 * 1024 * 1024, 300 * 1024 * 1024]);
    expect(readStory("bomb.zip", zip)).toBeNull();
  });

  it("limits what all the entries of a zip unpack to together", () => {
    const zip = zipSync({ "fake.z5": text("no story"), "zork1.z3": ZCODE });
    claimUnpackedSizes(zip, [200 * 1024 * 1024, 200 * 1024 * 1024]);

    expect(readStory("bombs.zip", zip)).toBeNull();
  });

  it("finds no story in a zip without one", () => {
    const zip = zipSync({ "readme.txt": text("hello") });

    expect(readStory("docs.zip", zip)).toBeNull();
  });
});

describe("findStoryFile", () => {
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

    expect(findStoryFile(rom)?.id).toBe(4);
  });

  it("prefers a story over a Blorb that may only hold its pictures", () => {
    const pictures = romFileFixture({
      id: 1,
      file_name: "zork0.blb",
      is_top_level: true,
    });
    const story = romFileFixture({
      id: 2,
      file_name: "zork0.z6",
      is_top_level: true,
    });

    expect(
      findStoryFile(detailedRomFixture({ files: [pictures, story] })),
    ).toBe(story);
    expect(findStoryFile(detailedRomFixture({ files: [pictures] }))).toBe(
      pictures,
    );
  });

  it("leaves a zip to be fetched as it is", () => {
    const rom = detailedRomFixture({
      files: [
        romFileFixture({ id: 1, file_name: "zork1.zip", is_top_level: true }),
      ],
    });

    expect(findStoryFile(rom)).toBeUndefined();
  });
});
