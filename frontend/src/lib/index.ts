// RomM v2 Component Library: barrel export.
//
// Only design-system *primitives* live here. Specializations (BackButton,
// PlatformTile, InfoPanel, …) belong under src/app/components/<feature>/
// and are imported directly, not through this barrel.
//
// Rule: every export below must make sense in an app that isn't RomM,
// and must ship a Storybook story. Engines (lib/<engine>/) are imported
// by path.
//
// Folders in ui/ mirror Storybook categories (primitives, forms, structural,
// menus, overlays, data, media).

// Primitives
export * from "./ui/primitives/RAlert";
export * from "./ui/primitives/RAvatar";
export * from "./ui/primitives/RBadge";
export * from "./ui/primitives/RButton";
export * from "./ui/primitives/RCard";
export * from "./ui/primitives/RChip";
export * from "./ui/primitives/RDivider";
export * from "./ui/primitives/REmptyState";
export * from "./ui/primitives/RIcon";
export * from "./ui/primitives/RImage";
export * from "./ui/primitives/RLetterHeading";
export * from "./ui/primitives/RMarquee";
export * from "./ui/primitives/RProgressCircular";
export * from "./ui/primitives/RProgressLinear";
export * from "./ui/primitives/RSegmentedControl";
export * from "./ui/primitives/RSkeletonBlock";
export * from "./ui/primitives/RSpinner";
export * from "./ui/primitives/RSteps";
export * from "./ui/primitives/RTabNav";
export * from "./ui/primitives/RTag";

// Forms
export * from "./ui/forms/RCheckbox";
export * from "./ui/forms/RComboboxField";
export * from "./ui/forms/RDateField";
export * from "./ui/forms/RDropzone";
export * from "./ui/forms/RForm";
export * from "./ui/forms/RRating";
export * from "./ui/forms/RSelect";
export * from "./ui/forms/RSlider";
export * from "./ui/forms/RSwitch";
export * from "./ui/forms/RTextField";

// Structural
export * from "./ui/structural/RCollapsible";
export * from "./ui/structural/RExpandTransition";
export * from "./ui/structural/RList";
export * from "./ui/structural/RListItem";
export * from "./ui/structural/RToolbar";
export * from "./ui/structural/RTooltip";
export * from "./ui/structural/RVirtualScroller";

// Menus
export * from "./ui/menus/RMenu";
export * from "./ui/menus/RMenuItem";

// Overlays
export * from "./ui/overlays/RCarousel";
export * from "./ui/overlays/RDialog";
export * from "./ui/overlays/RDrawer";

// Data
export * from "./ui/data/RSortHeader";
export * from "./ui/data/RTable";

// Media
export * from "./ui/media/RBox3D";

// (GameCard lives under app/components/GameCard/: it's a feature
// composite that depends on stores + useGameActions, not a lib primitive.)
