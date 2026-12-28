// RomM v2 Component Library: barrel export.
//
// Only design-system *primitives* live here. Specializations (BackButton,
// PlatformTile, InfoPanel, …) belong under src/components/<feature>/
// and are imported directly, not through this barrel.
//
// Rule: every export below must be general enough that two or more
// features depend on it, and must ship a Storybook story.
//
// Folders mirror Storybook categories (primitives, forms, structural,
// menus, overlays, data, media).

// Primitives
export * from "./primitives/RAlert";
export * from "./primitives/RAvatar";
export * from "./primitives/RBadge";
export * from "./primitives/RButton";
export * from "./primitives/RCard";
export * from "./primitives/RChip";
export * from "./primitives/RDivider";
export * from "./primitives/REmptyState";
export * from "./primitives/RIcon";
export * from "./primitives/RImage";
export * from "./primitives/RLetterHeading";
export * from "./primitives/RMarquee";
export * from "./primitives/RProgressCircular";
export * from "./primitives/RProgressLinear";
export * from "./primitives/RSegmentedControl";
export * from "./primitives/RSkeletonBlock";
export * from "./primitives/RSpinner";
export * from "./primitives/RSteps";
export * from "./primitives/RTabNav";
export * from "./primitives/RTag";

// Forms
export * from "./forms/RCheckbox";
export * from "./forms/RComboboxField";
export * from "./forms/RDateField";
export * from "./forms/RDropzone";
export * from "./forms/RForm";
export * from "./forms/RRating";
export * from "./forms/RSelect";
export * from "./forms/RSlider";
export * from "./forms/RSwitch";
export * from "./forms/RTextField";

// Structural
export * from "./structural/RCollapsible";
export * from "./structural/RExpandTransition";
export * from "./structural/RList";
export * from "./structural/RListItem";
export * from "./structural/RToolbar";
export * from "./structural/RTooltip";
export * from "./structural/RVirtualScroller";

// Menus
export * from "./menus/RMenu";
export * from "./menus/RMenuItem";

// Overlays
export * from "./overlays/RCarousel";
export * from "./overlays/RDialog";
export * from "./overlays/RDrawer";

// Data
export * from "./data/RSortHeader";
export * from "./data/RTable";

// Media
export * from "./media/RBox3D";
// RPdfViewer is left out: it bundles PDF.js, so import it from its own folder,
// in a lazy chunk.

// (GameCard lives under components/GameCard/: it's a feature
// composite that depends on stores + useGameActions, not a lib primitive.)
