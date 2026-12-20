import { UserPlus2 } from "lucide-react";
import { NewLeadDialog } from "./crm/NewLeadDialog";
import { useState, useEffect, useCallback, useRef } from "react";
import { X, Search, MessageCircle, Mail, Phone, User, Loader2, Plus } from "lucide-react";
import { useFrappePostCall } from "frappe-react-sdk";
import { Button, Input, Modal, Select, Avatar } from "./primitives";
import { toast } from "sonner";
import { showError } from "./ErrorDialog";
import { useSoftphoneContext } from "./voice/SoftphoneProvider";

/** Enough digits to be worth offering to dial. Deliberately loose — the server validates. */
function looksLikeNumber(text: string): boolean {
  return (text || "").replace(/\D/g, "").length >= 6;
}

interface NewConversationDialogProps {
  onClose: () => void;
  onConversationCreated: (threadId: string, identityName: string) => void;
  /** Open with this contact already selected (record pane → Start conversation). */
  initialIdentity?: IdentityResult | null;
}

type TabMode = "search" | "create";

interface IdentityResult {
  name: string;
  display_name: string;
  primary_email: string;
  primary_phone: string;
  primary_whatsapp: string;
}

interface ChannelAccount {
  name: string;
  account_name: string;
  channel: string;
  is_default_incoming: number;
  is_default_outgoing: number;
  wa_phone_id: string;
  email_address: string;
}

export function NewConversationDialog({
  onClose,
  onConversationCreated,
  initialIdentity,
}: NewConversationDialogProps) {
  const [tab, setTab] = useState<TabMode>("search");
  const [channel, setChannel] = useState<"whatsapp" | "email" | "voice">("whatsapp");
  // Calling is not a conversation to start, it is an action to take, so it does not go through
  // initiate_outbound — the number is handed to the softphone the same way the call button on a
  // thread does it, and the contact and thread are created by the call.
  const softphone = useSoftphoneContext();

  const [searchText, setSearchText] = useState("");
  const [identities, setIdentities] = useState<IdentityResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [selectedIdentity, setSelectedIdentity] = useState<IdentityResult | null>(initialIdentity ?? null);

  // The Leads page left the menu (2026-12-20): a lead without a chat is added from here.
  const [leadOpen, setLeadOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newPhone, setNewPhone] = useState("");
  const [newEmail, setNewEmail] = useState("");

  const [accounts, setAccounts] = useState<ChannelAccount[]>([]);
  const [selectedAccount, setSelectedAccount] = useState("");
  const [loadingAccounts, setLoadingAccounts] = useState(false);

  const [submitting, setSubmitting] = useState(false);
  const debounceRef = useRef<ReturnType<typeof setTimeout>>();

  const { call: searchIdentities } = useFrappePostCall(
    "excom.excom.api.subscribers.search_identities"
  );
  const { call: initiateOutbound } = useFrappePostCall(
    "excom.excom.api.chat.initiate_outbound"
  );
  const { call: fetchAccounts } = useFrappePostCall(
    "excom.excom.api.chat.get_channel_accounts"
  );

  const loadAccounts = useCallback(
    async (ch: string) => {
      setLoadingAccounts(true);
      try {
        const res = await fetchAccounts({ channel: ch });
        const list: ChannelAccount[] = (res as any)?.message || [];
        setAccounts(list);
        const defaultAcc = list.find((a) => a.is_default_outgoing) || list[0];
        setSelectedAccount(defaultAcc?.name || "");
      } catch {
        setAccounts([]);
        setSelectedAccount("");
      } finally {
        setLoadingAccounts(false);
      }
    },
    [fetchAccounts]
  );

  useEffect(() => {
    // No account list for a call: the line is decided server-side from the agent's own softphone.
    if (channel === "voice") return;
    loadAccounts(channel);
  }, [channel, loadAccounts]);

  const doSearch = useCallback(
    async (q: string) => {
      if (!q.trim()) {
        setIdentities([]);
        return;
      }
      setSearching(true);
      try {
        const res = await searchIdentities({ search: q, limit: 15 });
        setIdentities((res as any)?.message || []);
      } catch {
        setIdentities([]);
      } finally {
        setSearching(false);
      }
    },
    [searchIdentities]
  );

  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => doSearch(searchText), 300);
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [searchText, doSearch]);

  const handleSubmit = async () => {
    if (channel === "voice") {
      const number =
        tab === "create" ? newPhone.trim() : selectedIdentity?.primary_phone?.trim() || "";
      if (!number) {
        toast.error("This contact has no phone number to call.");
        return;
      }
      setSubmitting(true);
      try {
        const plan = await softphone?.dial(number, {
          displayName:
            tab === "create" ? newName.trim() || number : selectedIdentity?.display_name,
        });
        if (plan) onClose();
      } finally {
        setSubmitting(false);
      }
      return;
    }

    if (!selectedAccount) {
      toast.error("Please select an account to send from");
      return;
    }
    setSubmitting(true);
    try {
      const payload: Record<string, string> = { channel, account: selectedAccount };

      if (tab === "search" && selectedIdentity) {
        payload.omni_identity = selectedIdentity.name;
      } else if (tab === "create") {
        payload.display_name = newName.trim();
        if (channel === "whatsapp") {
          if (!newPhone.trim()) {
            toast.error("Phone number is required for WhatsApp");
            setSubmitting(false);
            return;
          }
          payload.phone = newPhone.trim();
        } else {
          if (!newEmail.trim()) {
            toast.error("Email is required");
            setSubmitting(false);
            return;
          }
          payload.email = newEmail.trim();
        }
      } else {
        toast.error("Select an identity or create a new one");
        setSubmitting(false);
        return;
      }

      const res = await initiateOutbound(payload);
      const data = (res as any)?.message;
      if (data?.thread_id) {
        toast.success("Conversation started");
        onConversationCreated(data.thread_id, data.omni_identity);
      } else {
        toast.error("Unexpected response");
      }
    } catch (err: unknown) {
      // The dialog says what the server said — including which role or team is missing — and offers
      // the whole thing on the clipboard. "Failed to start conversation" told nobody anything.
      showError(err, "starting a conversation");
    } finally {
      setSubmitting(false);
    }
  };

  const canSubmit =
    channel === "voice"
      ? // A call needs a number and a free line, not an account to send from.
        Boolean(softphone?.config?.enabled) &&
        softphone?.state.call.phase === "none" &&
        Boolean(
          (tab === "search" && selectedIdentity?.primary_phone) ||
            (tab === "create" && newPhone.trim()),
        )
      : selectedAccount &&
        ((tab === "search" && selectedIdentity) ||
          (tab === "create" &&
            ((channel === "whatsapp" && newPhone.trim()) ||
              (channel === "email" && newEmail.trim()))));

  const getAccountLabel = (acc: ChannelAccount): string => {
    const identifier = (acc as ChannelAccount & { identifier?: string; wa_display_phone?: string }).identifier || acc.email_address || (acc as ChannelAccount & { wa_display_phone?: string }).wa_display_phone || acc.wa_phone_id;
    return identifier
      ? `${acc.account_name} (${identifier})`
      : acc.account_name;
  };

  return (
    <Modal
      open
      onOpenChange={(v) => !v && onClose()}
      title="New conversation"
      width="max-w-lg"
      footer={
        <>
          <Button variant="ghost" className="mr-auto" onClick={() => setLeadOpen(true)} title="Add a lead without starting a chat"><UserPlus2 />New lead</Button>
          <NewLeadDialog open={leadOpen} onClose={() => setLeadOpen(false)} onCreated={() => { setLeadOpen(false); onClose(); }} />
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={!canSubmit || submitting} onClick={handleSubmit}>
            {submitting ? <Loader2 className="animate-spin" /> : channel === "voice" ? <Phone /> : <MessageCircle />}
            {channel === "voice" ? "Call" : "Start chat"}
          </Button>
        </>
      }
    >
        <div className="space-y-4">
          {/* Channel Selection */}
          <div>
            <label className="text-xs text-ink-3 mb-2 block font-medium">Channel</label>
            <div className="flex gap-2">
              <button
                onClick={() => setChannel("whatsapp")}
                className={`flex items-center gap-2 px-3 py-2.5 rounded-lg text-sm font-medium transition-all border ${
                  channel === "whatsapp"
                    ? "bg-crayon-green-tint text-crayon-green-text border-crayon-green-base/40"
                    : "bg-surface-sunken text-ink-3 border-border-strong hover:text-ink-2"
                }`}
              >
                <MessageCircle className="w-4 h-4" />
                WhatsApp
              </button>
              <button
                onClick={() => setChannel("email")}
                className={`flex items-center gap-2 px-3 py-2.5 rounded-lg text-sm font-medium transition-all border ${
                  channel === "email"
                    ? "bg-crayon-blue-tint text-crayon-blue-text border-crayon-blue-base/40"
                    : "bg-surface-sunken text-ink-3 border-border-strong hover:text-ink-2"
                }`}
              >
                <Mail className="w-4 h-4" />
                Email
              </button>
              {softphone?.config?.enabled && (
                <button
                  onClick={() => setChannel("voice")}
                  className={`flex items-center gap-2 px-3 py-2.5 rounded-lg text-sm font-medium transition-all border ${
                    channel === "voice"
                      ? "bg-crayon-teal-tint text-crayon-teal-text border-crayon-teal-base/40"
                      : "bg-surface-sunken text-ink-3 border-border-strong hover:text-ink-2"
                  }`}
                >
                  <Phone className="w-4 h-4" />
                  Call
                </button>
              )}
            </div>
          </div>

          {/* Account Selection — a call goes out on the agent's own line, chosen by the server,
              so there is nothing to pick here. */}
          <div hidden={channel === "voice"}>
            <label className="text-xs text-ink-3 mb-1.5 block font-medium">
              Send From Account
            </label>
            {loadingAccounts ? (
              <div className="flex items-center gap-2 py-2 text-xs text-ink-3">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                Loading accounts...
              </div>
            ) : accounts.length === 0 ? (
              <div className="bg-crayon-rose-tint border border-crayon-rose-base/40 rounded-lg p-3 text-xs text-crayon-rose-text">
                No {channel} accounts found. Create one in Excom Channel Account first.
              </div>
            ) : (
              <Select value={selectedAccount} onChange={(e) => setSelectedAccount(e.target.value)}>
                {accounts.map((acc) => (
                  <option key={acc.name} value={acc.name}>
                    {getAccountLabel(acc)}
                    {acc.is_default_outgoing ? " (default)" : ""}
                  </option>
                ))}
              </Select>
            )}
          </div>

          {/* Tabs */}
          <div className="flex gap-1 bg-surface-sunken rounded-lg p-1">
            <button
              onClick={() => { setTab("search"); setSelectedIdentity(null); }}
              className={`flex-1 px-3 py-2 rounded-md text-xs font-medium transition-all ${
                tab === "search"
                  ? "bg-surface-active text-ink-1"
                  : "text-ink-3 hover:text-ink-2"
              }`}
            >
              <Search className="w-3 h-3 inline mr-1.5" />
              Existing Contact
            </button>
            <button
              onClick={() => { setTab("create"); setSelectedIdentity(null); }}
              className={`flex-1 px-3 py-2 rounded-md text-xs font-medium transition-all ${
                tab === "create"
                  ? "bg-surface-active text-ink-1"
                  : "text-ink-3 hover:text-ink-2"
              }`}
            >
              <Plus className="w-3 h-3 inline mr-1.5" />
              New Contact
            </button>
          </div>

          {/* Search Tab */}
          {tab === "search" && (
            <div className="space-y-3">
              <div className="relative">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-ink-3" />
                <Input
                  placeholder="Search by name, phone, email..."
                  value={searchText}
                  onChange={(e) => setSearchText(e.target.value)}
                  className="pl-10 bg-surface-sunken border-border-strong text-ink-1"
                  autoFocus
                />
              </div>

              <div className="max-h-56 overflow-y-auto space-y-1 rounded-lg border border-border">
                {searching && (
                  <div className="flex items-center justify-center py-4">
                    <Loader2 className="w-5 h-5 text-crayon-blue-text animate-spin" />
                  </div>
                )}
                {!searching && identities.length === 0 && searchText.trim() && (
                  <div className="text-center py-4 text-sm text-ink-3">
                    No identities found
                  </div>
                )}
                {!searching && identities.length === 0 && !searchText.trim() && (
                  <div className="text-center py-4 text-sm text-ink-3">
                    Start typing to search
                  </div>
                )}
                {identities.map((id) => (
                  <button
                    key={id.name}
                    onClick={() => setSelectedIdentity(id)}
                    className={`w-full text-left px-3 py-2.5 flex items-center gap-3 transition-colors ${
                      selectedIdentity?.name === id.name
                        ? "bg-crayon-blue-tint border-l-2 border-crayon-blue-base/40"
                        : "hover:bg-surface-sunken border-l-2 border-transparent"
                    }`}
                  >
                    <Avatar name={id.display_name || id.name} size={32} />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm text-ink-1 font-medium truncate">
                        {id.display_name || id.name}
                      </p>
                      <div className="flex items-center gap-3 text-xs text-ink-3">
                        {id.primary_phone && (
                          <span className="flex items-center gap-1">
                            <Phone className="w-3 h-3" />
                            {id.primary_phone}
                          </span>
                        )}
                        {id.primary_email && (
                          <span className="flex items-center gap-1">
                            <Mail className="w-3 h-3" />
                            {id.primary_email}
                          </span>
                        )}
                      </div>
                    </div>
                  </button>
                ))}
              </div>

              {/* Searching a number that nobody has spoken to yet is the normal way to reach a new
                  lead. Leaving the agent at "No identities found" with a dead button made them
                  guess that the answer was a different tab. */}
              {channel === "voice" && !selectedIdentity && looksLikeNumber(searchText) && (
                <div className="flex items-center gap-2 rounded-lg border border-crayon-teal-base/40 bg-crayon-teal-tint p-3">
                  <Phone className="w-4 h-4 shrink-0 text-crayon-teal-text" />
                  <p className="min-w-0 flex-1 text-sm text-ink-1">
                    Call <span className="font-medium">{searchText.trim()}</span> without saving a
                    contact first
                  </p>
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={submitting || softphone?.state.call.phase !== "none"}
                    onClick={() => {
                      setTab("create");
                      setNewPhone(searchText.trim());
                    }}
                  >
                    Use this number
                  </Button>
                </div>
              )}

              {selectedIdentity && (
                <div className="bg-crayon-blue-tint border border-crayon-blue-base/40 rounded-lg p-3 flex items-center gap-3">
                  <User className="w-4 h-4 text-crayon-blue-text shrink-0" />
                  <div className="min-w-0 flex-1">
                    <p className="text-sm text-ink-1 font-medium truncate">
                      {selectedIdentity.display_name || selectedIdentity.name}
                    </p>
                    <p className="text-xs text-ink-3 truncate">
                      {channel === "whatsapp"
                        ? selectedIdentity.primary_whatsapp || selectedIdentity.primary_phone || "No phone"
                        : selectedIdentity.primary_email || "No email"}
                    </p>
                  </div>
                  <button
                    onClick={() => setSelectedIdentity(null)}
                    className="p-1 rounded hover:bg-surface-active text-ink-3 hover:text-ink-1"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Create Tab */}
          {tab === "create" && (
            <div className="space-y-3">
              <div>
                <label className="text-xs text-ink-3 mb-1 block">Name</label>
                <Input
                  placeholder="Contact name"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  className="bg-surface-sunken border-border-strong text-ink-1"
                  autoFocus
                />
              </div>
              {(channel === "whatsapp" || channel === "voice") && (
                <div>
                  <label className="text-xs text-ink-3 mb-1 block">
                    Phone Number <span className="text-crayon-rose-text">*</span>
                  </label>
                  <Input
                    placeholder="+91 98765 43210"
                    value={newPhone}
                    onChange={(e) => setNewPhone(e.target.value)}
                    className="bg-surface-sunken border-border-strong text-ink-1"
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && channel === "voice" && canSubmit) handleSubmit();
                    }}
                  />
                  <p className="text-xs text-ink-3 mt-1">
                    {channel === "voice"
                      ? "A local number is fine — 9876543210 works."
                      : "Include country code (e.g. +91)"}
                  </p>
                </div>
              )}
              {channel === "email" && (
                <div>
                  <label className="text-xs text-ink-3 mb-1 block">
                    Email Address <span className="text-crayon-rose-text">*</span>
                  </label>
                  <Input
                    placeholder="contact@example.com"
                    value={newEmail}
                    onChange={(e) => setNewEmail(e.target.value)}
                    className="bg-surface-sunken border-border-strong text-ink-1"
                  />
                </div>
              )}
            </div>
          )}
        </div>

    </Modal>
  );
}
