import { useQuery } from "@tanstack/react-query";
import { adminApi } from "@/lib/api/adminClient";

/** The signed-in platform admin (role and permissions decide which controls are shown). */
export function usePlatformMe() {
  return useQuery({
    queryKey: ["platform", "me"],
    queryFn: adminApi.me,
    staleTime: 60_000,
  });
}
