/** Human-facing identity for a channel role.
 *
 * ``name`` remains the stable @mention key and ``backend`` remains the icon
 * source. A generated role is the primary label so the chat reads like a
 * team conversation instead of a list of vendor CLI names.
 */
export interface DisplayMember {
  name?: string;
  display_name?: string;
  role?: string;
}

export function memberLabel(member?: DisplayMember | null): string {
  return member?.role?.trim() || member?.display_name?.trim() || member?.name?.trim() || "Agent";
}

export function memberSubline(member?: DisplayMember | null): string {
  if (!member) return "Agent";
  const parts: string[] = [];
  const display = member.display_name?.trim();
  const label = memberLabel(member);
  if (display && display !== label) parts.push(display);
  if (member.name?.trim()) parts.push(`@${member.name.trim()}`);
  return parts.join(" · ") || "Agent";
}
