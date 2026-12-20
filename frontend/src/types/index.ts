export interface ThreadTag {
  tag: string;
  tag_name: string;
  color: string;
}

export interface ExcomThread {
  name: string;
  display_name: string;
  primary_phone: string;
  last_message_at: string;
  last_message_preview: string;
  last_message_direction: "Inbound" | "Outbound";
  unread_count: number;
  status: string;
  assigned_to: string;
  assigned_team?: string;
  assigned_team_name?: string;
  omni_identity: string;
  channel: string;
  account: string;
  primary_email?: string;
  company?: string;
  assigned_to_name?: string;
  assigned_to_avatar?: string;
  tags?: ThreadTag[];
  broadcast_delivery_status?: string;
  /** "Other": newsletters, notifications, automated mail — out of the main inbox (services/inbox_lane.py). */
  inbox_lane?: string;
  /** 0 when this person's teams are not allowed on the conversation's account (read-only for them). */
  can_send?: number;
  assigned_to_enabled?: number;
  kinds?: ContactKind[];
  /** The newest note about the person, wherever written (services/notes.latest_notes). */
  latest_note?: LatestNote | null;
  closure_outcome?: string;
  closure_reason?: string;
  /** Excom AI (HLD-007): the agent handling this conversation, and whether it waits for a person. */
  ai_agent?: string;
  ai_mode?: string;
  ai_intent?: string;
  ai_stage?: string;
  closed_by?: string;
  closed_at?: string;
}

/** Linked ERP record kind for the inbox row: Customer · Supplier · Employee · Opportunity · Lead (+ customer_type). */
export interface ContactKind {
  doctype: string;
  name: string;
  customer_type?: string;
  status?: string;
  stage?: string;
}

export interface ExcomMessage {
  name: string;
  direction: "Inbound" | "Outbound";
  message_type: string;
  content_text: string;
  media_file: string;
  delivery_status: string;
  creation: string;
  provider_timestamp?: string;
  provider_message_id: string;
  reply_to: string;
  created_by_user: string;
  sender_name: string;
  is_internal?: number;
  content_json?: string;
  is_pinned?: number;
  pinned_by?: string;
  reactions?: Record<string, string[]>;
  reply_to_content?: string;
  reply_to_direction?: string;
  reply_to_sender?: string;
  failure_reason?: string;
  /** Email: the mailbox folder it sits in, and its flag (channels/email/mailbox.py). */
  mail_folder?: string;
  mail_flagged?: number;
}

export interface Account {
  id: string;
  name: string;
  identifier: string;
  channel: string;
  isActive: boolean;
  hasAccess: boolean;
}

export interface Message {
  id: string;
  content: string;
  timestamp: Date;
  sender: "user" | "contact" | "ai";
  status?: "sent" | "delivered" | "read" | "failed" | "queued" | "scheduled";
  scheduledAt?: Date;
  type?: "text" | "image" | "video" | "audio" | "document" | "sticker" | "location" | "template" | "email" | "interactive" | "flow" | "reaction" | "contact" | "button" | "call" | "order";
  mediaUrl?: string;
  channel?: string;
  isInternal?: boolean;
  /** Internal notes are Comments; this says which document holds it. */
  noteOn?: { doctype: string; name: string };
  isEmail?: boolean;
  mailFolder?: string;
  mailFlagged?: boolean;
  contentJson?: string;
  rawDirection?: "Inbound" | "Outbound";
  sentBy?: {
    name: string;
    avatar: string;
  };
  accountUsed?: {
    id: string;
    name: string;
    identifier: string;
    channel?: string;
  };
  isPinned?: boolean;
  reactions?: Record<string, string[]>;
  replyTo?: {
    id: string;
    content: string;
    sender: string;
    direction: string;
  };
  failureReason?: string;
}

export interface ContactInfo {
  email: string;
  phone: string;
  company?: string;
  erpEntity?: {
    type: string;
    id: string;
    value?: string;
  };
}

export interface UnifiedContact {
  id: string;
  contactName: string;
  contactAvatar: string;
  contactInfo: ContactInfo;
  status: "online" | "offline" | "away";
  lastMessage: string;
  timestamp: Date;
  totalUnreadCount: number;
  aiStatus?: "active" | "human-takeover";
  assignedTo?: {
    name: string;
    avatar: string;
  };
  allAccounts: Account[];
  activeAccountId: string;
  allMessages: Message[];
  channels: string[];
  tags?: ThreadTag[];
  broadcastDeliveryStatus?: string;
  /** Additive fields used by the P1 tree (legacy ignores them). */
  assignedToUser?: string;
  assignedTeam?: string;
  assignedTeamName?: string;
  lastMessageDirection?: "Inbound" | "Outbound";
  threads?: ExcomThread[];
  /** false when the assignee's user account is disabled → treated as unassigned. */
  assignedToEnabled?: boolean;
  kinds?: ContactKind[];
  closure?: { outcome: string; reason?: string; by?: string; at?: string };
  latestNote?: LatestNote | null;
}

export interface LatestNote {
  text: string;
  by: string;
  at: string;
  on_doctype: string;
}

export interface Conversation {
  id: string;
  contactName: string;
  contactAvatar: string;
  channel: string;
  lastMessage: string;
  timestamp: Date;
  unreadCount: number;
  status: "online" | "offline" | "away";
  aiStatus?: "active" | "human-takeover";
  assignedTo?: {
    name: string;
    avatar: string;
  };
  contactInfo: ContactInfo;
  activeAccount: Account;
  otherAccounts: Account[];
  messages: Message[];
  hiddenMessageCount?: number;
}
