import { ref } from "vue";
import api from "@/services/api";
import type {
  Body_add_user_api_users_post as AddUserInput,
  Body_create_user_from_invite_api_users_register_post as RegisterUserInput,
  Body_refresh_retro_achievements_api_users__id__ra_refresh_post as RefreshRetroAchievementsInput,
  EarnedAchievementsSchema,
  InviteLinkSchema,
  UserSchema,
} from "@/__generated__";

export const userApi = api;

async function createUser({
  username,
  password,
  email,
  role,
}: {
  username: string;
  password: string;
  email: string;
  role: string;
}) {
  const payload: AddUserInput = { username, password, email, role };
  return api.post<UserSchema>("/users", payload);
}

async function createInviteLink({
  role,
  expiration,
}: {
  role: string;
  expiration?: number;
}) {
  const params: Record<string, string | number> = { role };
  if (expiration !== undefined) {
    params.expiration = expiration;
  }
  return api.post<InviteLinkSchema>("/users/invite-link", {}, { params });
}

async function registerUser(
  username: string,
  email: string,
  password: string,
  token: string,
) {
  const payload: RegisterUserInput = { username, email, password, token };
  return api.post<UserSchema>("/users/register", payload);
}

async function fetchUsers() {
  return api.get<UserSchema[]>("/users");
}

async function fetchUser(user: Pick<UserSchema, "id">) {
  return api.get<UserSchema>(`/users/${user.id}`);
}

async function fetchCurrentUser() {
  return api.get<UserSchema | null>("/users/me");
}

async function updateUser({
  id,
  avatar,
  ...attrs
}: Partial<UserSchema> & {
  avatar?: File;
  password?: string;
  current_password?: string | undefined;
}) {
  return api.put<UserSchema>(
    `/users/${id}`,
    {
      avatar: avatar || null,
      username: attrs.username,
      password: attrs.password,
      current_password: attrs.current_password,
      email: attrs.email,
      enabled: attrs.enabled,
      role: attrs.role,
      ra_username: attrs.ra_username,
      ui_settings: attrs.ui_settings,
    },
    {
      headers: {
        "Content-Type": avatar
          ? "multipart/form-data"
          : "application/x-www-form-urlencoded",
      },
    },
  );
}

async function deleteUser(user: UserSchema) {
  return api.delete(`/users/${user.id}`);
}

const earnedAchievementsPayload = ref<EarnedAchievementsSchema | null>(null);
let earnedAchievementsInFlight: Promise<void> | null = null;
let earnedAchievementsGeneration = 0;

export function resetEarnedAchievements(): void {
  earnedAchievementsGeneration += 1;
  earnedAchievementsInFlight = null;
  earnedAchievementsPayload.value = null;
}

export function useEarnedAchievementsState() {
  return {
    payload: earnedAchievementsPayload,
    load: loadEarnedAchievements,
  };
}

// Drops a request that started before a sync finished, then reloads.
export function refreshEarnedAchievements(): Promise<void> {
  earnedAchievementsGeneration += 1;
  earnedAchievementsInFlight = null;
  return loadEarnedAchievements();
}

// A failed request keeps the last results, so the Home row does not vanish.
function loadEarnedAchievements(): Promise<void> {
  if (earnedAchievementsInFlight) return earnedAchievementsInFlight;
  const generation = earnedAchievementsGeneration;
  earnedAchievementsInFlight = (async () => {
    try {
      const { data } = await api.get<EarnedAchievementsSchema>(
        "/users/me/earned-achievements",
      );
      if (generation !== earnedAchievementsGeneration) return;
      earnedAchievementsPayload.value = data;
    } catch (error) {
      console.error("Couldn't load earned achievements", error);
    } finally {
      if (generation === earnedAchievementsGeneration) {
        earnedAchievementsInFlight = null;
      }
    }
  })();
  return earnedAchievementsInFlight;
}

async function refreshRetroAchievements({
  id,
  incremental = false,
}: {
  id: number;
  incremental?: boolean;
}) {
  const payload: RefreshRetroAchievementsInput = { incremental };
  return api.post<void>(`/users/${id}/ra/refresh`, payload);
}

export default {
  createUser,
  createInviteLink,
  registerUser,
  fetchUsers,
  fetchUser,
  fetchCurrentUser,
  updateUser,
  deleteUser,
  refreshRetroAchievements,
};
