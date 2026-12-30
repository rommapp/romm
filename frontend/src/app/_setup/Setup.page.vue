^
<script setup lang="ts">
// Setup: three-step first-run wizard. Orchestrates library info loading,
// platform selection, admin user creation, and metadata source review.
// The wizard owns all wizard-level state (current step, selection set,
// admin form, async flight); the per-step components are pure UI that
// emit input changes back to the orchestrator.
import { computed, onMounted, ref } from "vue";
import { useI18n } from "vue-i18n";
import { useRouter } from "vue-router";
import type { SetupLibraryResponse } from "@/__generated__";
import SetupStepAdmin from "@/app/_setup/SetupStepAdmin.vue";
import type { AdminUserDraft } from "@/app/_setup/SetupStepAdmin.vue";
import SetupStepMetadata from "@/app/_setup/SetupStepMetadata.vue";
import SetupStepPlatforms from "@/app/_setup/SetupStepPlatforms.vue";
import DocsLink from "@/app/components/shared/DocsLink.vue";
import RommLogo from "@/app/components/shared/RommLogo.vue";
import { useSnackbar } from "@/app/composables/useSnackbar";
import { refetchCSRFToken } from "@/app/services/api";
import identityApi from "@/app/services/api/identity";
import setupApi from "@/app/services/api/setup";
import userApi from "@/app/services/api/user";
import storeAuth from "@/app/stores/auth";
import storeHeartbeat from "@/app/stores/heartbeat";
import { errorMessage } from "@/app/utils/errorMessage";
import { RButton, RIcon, RSpinner, RSteps } from "@/lib";

const { t } = useI18n();
const router = useRouter();
const heartbeat = storeHeartbeat();
const auth = storeAuth();
const snackbar = useSnackbar();

const TOTAL_STEPS = 3;

const step = ref<1 | 2 | 3>(1);
// Direction of the last step change, used to pick the slide transition.
// "forward": slide left out, slide in from the right.
// "back":    slide right out, slide in from the left.
const stepDirection = ref<"forward" | "back">("forward");

// Step 1: library + platforms
const EMPTY_LIBRARY_INFO: SetupLibraryResponse = {
  library_ready: false,
  library_structure: "",
  existing_platforms: [],
  supported_platforms: [],
  skip_empty_platforms: false,
  config_writable: false,
};
const libraryInfo = ref<SetupLibraryResponse>({ ...EMPTY_LIBRARY_INFO });
// Starts true so the first paint shows the spinner, not an empty flash.
const loadingLibrary = ref(true);
// Non-null when the library probe failed, so the step 1 body swaps to an inline
// error with a retry instead of silently showing an empty platform list.
const libraryError = ref<string | null>(null);
const selectedNewPlatforms = ref<string[]>([]);
const skipEmptyPlatforms = ref(false);

// Step 2: admin user
const adminUser = ref<AdminUserDraft>({
  username: "",
  email: "",
  password: "",
  repeatPassword: "",
});
const adminFormValid = ref(false);

// Step 3: metadata (purely informational)

// Final submission
const submitting = ref(false);

const stepTitle = computed(() => {
  switch (step.value) {
    case 1:
      return t("setup.library-structure-step");
    case 2:
      return t("setup.admin-user-step");
    case 3:
      return t("setup.check-metadata-step");
    default:
      return "";
  }
});

const canProceed = computed(() => {
  if (step.value === 1) return !loadingLibrary.value;
  if (step.value === 2) {
    const u = adminUser.value;
    return (
      adminFormValid.value &&
      !!u.username &&
      !!u.password &&
      !!u.repeatPassword &&
      u.password === u.repeatPassword
    );
  }
  return true;
});

const isFirstStep = computed(() => step.value === 1);
const isLastStep = computed(() => step.value === TOTAL_STEPS);

async function loadLibraryInfo() {
  loadingLibrary.value = true;
  libraryError.value = null;
  try {
    const { data } = await setupApi.getLibraryInfo();
    if (data) {
      libraryInfo.value = data;
      skipEmptyPlatforms.value = data.skip_empty_platforms;
    }
  } catch (err) {
    console.error("Failed to load setup library info:", err);
    libraryError.value = t("setup.loading-library-failed");
  } finally {
    loadingLibrary.value = false;
  }
}

function prev() {
  if (step.value > 1) {
    stepDirection.value = "back";
    step.value = (step.value - 1) as 1 | 2 | 3;
  }
}

function next() {
  if (!canProceed.value) return;
  if (step.value < TOTAL_STEPS) {
    stepDirection.value = "forward";
    step.value = (step.value + 1) as 1 | 2 | 3;
    return;
  }
  void finishWizard();
}

async function finishWizard() {
  submitting.value = true;
  try {
    const hasNewPlatforms = selectedNewPlatforms.value.length > 0;
    const skipEmptyChanged =
      skipEmptyPlatforms.value !== libraryInfo.value.skip_empty_platforms;
    if (hasNewPlatforms || skipEmptyChanged) {
      const { data } = await setupApi.createPlatforms(
        selectedNewPlatforms.value,
        skipEmptyChanged ? skipEmptyPlatforms.value : undefined,
      );
      if (hasNewPlatforms) {
        snackbar.success(data.message, { icon: "mdi-check-circle" });
      }
    }

    const { data: createdUser } = await userApi.createUser({
      username: adminUser.value.username,
      email: adminUser.value.email,
      password: adminUser.value.password,
      role: "admin",
    });

    // If the user picked an avatar, we need to be authenticated to PUT
    // it on the just-created account. Log in with the chosen credentials
    // then upload. Failures here are non-fatal (the account still
    // exists; user can set the avatar later from profile settings).
    if (adminUser.value.avatar) {
      try {
        await identityApi.login(
          adminUser.value.username,
          adminUser.value.password,
        );
        await refetchCSRFToken();
        await userApi.updateUser({
          id: createdUser.id,
          avatar: adminUser.value.avatar,
        });
        await auth.fetchCurrentUser();
        await heartbeat.fetchHeartbeat();
        void router.push({ name: "home" });
        return;
      } catch (avatarErr) {
        snackbar.warning(
          t("login.avatar-save-warning", {
            error: errorMessage(avatarErr),
          }),
          { icon: "mdi-alert-circle" },
        );
      }
    }

    await refetchCSRFToken();
    await heartbeat.fetchHeartbeat();
    void router.push({ name: "login" });
  } catch (err) {
    snackbar.error(
      `${t("setup.creating-platforms-failed")}: ${errorMessage(err)}`,
      { icon: "mdi-close-circle" },
    );
  } finally {
    submitting.value = false;
  }
}

onMounted(loadLibraryInfo);
</script>

<template>
  <div class="r-setup">
    <header class="r-setup__header">
      <RommLogo :width="56" class="r-setup__logo" />
      <RSteps :current="step" :total="TOTAL_STEPS" :direction="stepDirection" />
      <div class="r-setup__title">
        <span class="r-setup__step-of">
          {{ t("setup.step-of", { current: step, total: TOTAL_STEPS }) }}
        </span>
        <div class="r-setup__heading">
          <h2>{{ stepTitle }}</h2>
          <DocsLink
            v-if="step === 3"
            docs="metadata-providers"
            :topic="t('scan.metadata-sources')"
          />
        </div>
      </div>
    </header>

    <div class="r-setup__body">
      <div v-if="loadingLibrary && step === 1" class="r-setup__loading">
        <RSpinner />
        <span>{{ t("setup.loading-library") }}</span>
      </div>

      <div
        v-else-if="libraryError && step === 1"
        class="r-setup__error"
        role="alert"
      >
        <RIcon icon="mdi-alert-circle-outline" :size="32" />
        <span>{{ libraryError }}</span>
        <RButton
          variant="flat"
          color="primary"
          prepend-icon="mdi-refresh"
          @click="loadLibraryInfo"
        >
          {{ t("common.try-again") }}
        </RButton>
      </div>

      <Transition
        v-else
        :name="
          stepDirection === 'forward'
            ? 'r-setup-step-forward'
            : 'r-setup-step-back'
        "
        mode="out-in"
      >
        <SetupStepPlatforms
          v-if="step === 1"
          key="step-1"
          v-model:selected-new-platforms="selectedNewPlatforms"
          v-model:skip-empty-platforms="skipEmptyPlatforms"
          :library-info="libraryInfo"
        />
        <SetupStepAdmin
          v-else-if="step === 2"
          key="step-2"
          v-model="adminUser"
          v-model:valid="adminFormValid"
          @submit="next"
        />
        <SetupStepMetadata v-else-if="step === 3" key="step-3" />
      </Transition>
    </div>

    <footer class="r-setup__footer">
      <RButton
        v-if="!isFirstStep"
        variant="text"
        :disabled="submitting"
        prepend-icon="mdi-chevron-left"
        @click="prev"
      >
        {{ t("setup.previous") }}
      </RButton>

      <div class="r-setup__footer-spacer" />

      <RButton
        variant="flat"
        color="primary"
        :append-icon="isLastStep ? 'mdi-check' : 'mdi-chevron-right'"
        :loading="submitting"
        :disabled="!canProceed || submitting"
        @click="next"
      >
        {{ isLastStep ? t("setup.finish") : t("setup.next") }}
      </RButton>
    </footer>
  </div>
</template>

<style scoped>
.r-setup {
  width: 100%;
  max-width: 1080px;
  /* Flex item inside the centred auth stage: without `min-width: 0` it keeps
     its min-content width and, on a phone narrower than that, spills past the
     viewport instead of shrinking. Letting it shrink lets `overflow: hidden`
     clip the inner chrome cleanly. */
  min-width: 0;
  height: min(86dvh, 880px);
  display: flex;
  flex-direction: column;
  background: linear-gradient(
    180deg,
    color-mix(in srgb, var(--r-color-canvas-bg-deep) 65%, transparent) 0%,
    color-mix(in srgb, var(--r-color-canvas-bg-deep) 65%, transparent) 100%
  );
  backdrop-filter: blur(20px);
  border: 1px solid var(--r-color-border);
  border-radius: var(--r-radius-lg);
  box-shadow: var(--r-elev-4);
  overflow: hidden;
}

.r-setup__header {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  gap: var(--r-space-4);
  padding: var(--r-space-5) var(--r-space-6) var(--r-space-4);
  border-bottom: 1px solid var(--r-color-border);
}

.r-setup__logo {
  filter: drop-shadow(
    0 0 16px color-mix(in srgb, var(--r-color-brand-primary) 30%, transparent)
  );
  justify-self: start;
}

.r-setup__title {
  grid-column: 1 / -1;
  text-align: center;
  margin-top: var(--r-space-3);
}

.r-setup__heading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
}

.r-setup__title h2 {
  margin: 0;
  font-size: var(--r-font-size-lg);
  font-weight: var(--r-font-weight-semibold);
  color: var(--r-color-fg);
}

.r-setup__step-of {
  display: block;
  font-size: var(--r-font-size-xs);
  text-transform: uppercase;
  letter-spacing: 0.1em;
  color: var(--r-color-fg-muted);
  margin-bottom: var(--r-space-1);
}

.r-setup__body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  padding: var(--r-space-5) var(--r-space-6);
}

.r-setup__loading {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--r-space-4);
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}

.r-setup__error {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--r-space-4);
  padding: var(--r-space-6);
  text-align: center;
  color: var(--r-color-danger);
  font-size: var(--r-font-size-sm);
}

.r-setup__footer {
  display: flex;
  align-items: center;
  gap: var(--r-space-3);
  padding: var(--r-space-4) var(--r-space-6);
  border-top: 1px solid var(--r-color-border);
}

.r-setup__footer-spacer {
  flex: 1 1 auto;
}

/* Step transitions slide horizontally based on direction. The fade
   keeps the overlap clean during the brief out-in handoff. */
.r-setup-step-forward-enter-active,
.r-setup-step-back-enter-active {
  transition:
    transform 320ms cubic-bezier(0.2, 0.8, 0.2, 1),
    opacity 280ms ease-out;
}

.r-setup-step-forward-leave-active,
.r-setup-step-back-leave-active {
  transition:
    transform 220ms cubic-bezier(0.4, 0, 0.7, 0.2),
    opacity 200ms ease-in;
}

.r-setup-step-forward-enter-from {
  opacity: 0;
  transform: translateX(40px);
}
.r-setup-step-forward-leave-to {
  opacity: 0;
  transform: translateX(-40px);
}

.r-setup-step-back-enter-from {
  opacity: 0;
  transform: translateX(-40px);
}
.r-setup-step-back-leave-to {
  opacity: 0;
  transform: translateX(40px);
}

/* Small tablets (sm): the fixed-height card keeps header + footer pinned and
   the BODY scrolls, instead of the desktop fixed-pane model where each list
   scrolled in its own box. (xs overrides this below: the whole card flows
   and the auth stage scrolls.) */
html[data-bp~="sm-and-down"] .r-setup__body {
  /* Body clips; each step scrolls its own content region internally (the
     platform lists, the metadata list), keeping header + footer pinned. */
  overflow: hidden;
}

/* Phones: the card fills the auth stage via a definite flex cross-size
   (align-self: stretch, NOT height:100%, whose percentage collapses on a
   reactive re-layout). Header + footer stay pinned; the step's lists region
   scrolls internally, like desktop. */
html[data-bp~="xs"] .r-setup {
  align-self: stretch;
  height: auto;
  max-height: none;
}
html[data-bp~="xs"] .r-setup__header {
  /* Logo is hidden on xs, so the 1fr/auto/1fr grid would strand the step
     dots in the left track. Stack the header (steps over title), centred. */
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: var(--r-space-4) var(--r-space-4) var(--r-space-3);
}
html[data-bp~="xs"] .r-setup__body {
  overflow: hidden;
  padding: var(--r-space-4);
}
html[data-bp~="xs"] .r-setup__footer {
  padding: var(--r-space-3) var(--r-space-4);
}
/* The RomM isotype eats vertical room in the phone header; the step dots and
   title carry the wizard identity, so drop it on xs. */
html[data-bp~="xs"] .r-setup__logo {
  display: none;
}
</style>
