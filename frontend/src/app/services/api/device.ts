import type {
  ConsoleProbePayload,
  ConsoleProbeResponse,
  DeviceSchema,
  DeviceUpdatePayload,
} from "@/__generated__";
import api from "@/app/services/api";

async function fetchDevices() {
  return api.get<DeviceSchema[]>("/devices");
}

async function fetchOnlineDeviceIds() {
  return api.get<string[]>("/devices/online");
}

async function updateDevice(id: string, payload: DeviceUpdatePayload) {
  return api.put<DeviceSchema>(`/devices/${encodeURIComponent(id)}`, payload);
}

async function deleteDevice(id: string) {
  return api.delete(`/devices/${encodeURIComponent(id)}`);
}

/** Check that a console's FTP server answers, and list its user profiles. */
async function probeConsole(payload: ConsoleProbePayload) {
  return api.post<ConsoleProbeResponse>("/devices/console-probe", payload);
}

export default {
  fetchDevices,
  fetchOnlineDeviceIds,
  updateDevice,
  deleteDevice,
  probeConsole,
};
