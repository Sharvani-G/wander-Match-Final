import type { Trip } from '../types/trip'
import type { Proposal } from '../types/proposal'
import type { Branch } from '../types/branch'

const BASE = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000'

export async function apiFetch<T = any>(
  path: string,
  options: RequestInit = {},
  getToken?: () => Promise<string | null>
): Promise<T> {
  const isFormData = options.body instanceof FormData
  const headers: Record<string, string> = isFormData
    ? {}
    : {
        'Content-Type': 'application/json',
      }
  if (getToken) {
    const token = await getToken()
    if (token) headers['Authorization'] = `Bearer ${token}`
  }
  const res = await fetch(`${BASE}${path}`, {
    ...options,
    headers: {
      ...headers,
      ...options.headers,
    },
  })
  if (!res.ok) {
    const errorText = await res.text().catch(() => '')
    throw new Error(`API error ${res.status}: ${errorText || res.statusText}`)
  }
  return res.json()
}

export interface CreateTripInput {
  title: string
  destinationCity: string
  startDate: string
  endDate: string
  partySize: number
  mode: 'Mode A' | 'Mode NA'
  notes?: string
}

export interface CreateProposalInput {
  itmId: string
  trpId: string
  usrId?: string
  title: string
  rationale: string // field name is rationale NOT description
  entityType: string
  entityId: string
  costDelta: string // costDelta NOT estimatedCost, sent as string
  currency: string
}

export interface CastVoteInput {
  prpId: string
  usrId: string
  value: 'yes' | 'no'
  comment: string | null
}

export interface TripProposalRecord {
  prpId: string
  itmId: string
  dayIndex: number
  slotTitle: string
  title: string
  rationale: string
  action: string
  isAiSuggestion: boolean
  costDelta: number
  currency: string
  status: string
  isFrozen?: boolean
  proposedByUserId: string
  proposedByName: string
  closesAt: string | null
  yesVotes: number
  noVotes: number
  votes: Array<{ userId: string; value: 'yes' | 'no'; comment: string | null }>
  createdAt: string | null
}

export interface ReconcileResult {
  mode?: string
  round?: number
  compromise_title?: string
  rationale?: string
  whatHappened?: string
  concernsRemain?: string
  recommendation?: string
  status?: string
  closes_at?: string
  proposal_id?: string
}

export interface ReplyPreview {
  messageId: string
  senderName: string
  content: string
}

export interface ChatAttachment {
  fileName: string
  fileUrl: string
  mimeType?: string | null
  fileSize?: number | null
}

export interface ChatMessage {
  msgId: string
  trpId: string
  usrId: string
  displayName: string
  text: string
  sentAt: string
  proposalId?: string
  replyTo?: ReplyPreview | null
  attachment?: ChatAttachment | null
}

export interface SendMessageInput {
  trpId: string
  text: string
  replyToMessageId?: string
  replyToSender?: string
  replyToContent?: string
  attachment?: ChatAttachment | null
}

export interface ProposeChatResult {
  prpId: string
  status: string
}

// GET all trips for current user
export async function getTrips(getToken: () => Promise<string | null>): Promise<Trip[]> {
  return apiFetch<Trip[]>('/api/trips', {}, getToken)
}

// GET single trip with full itinerary + members + proposals
export async function getTrip(trpId: string, getToken: () => Promise<string | null>): Promise<Trip> {
  return apiFetch<Trip>(`/api/trips/${trpId}`, {}, getToken)
}

// POST create trip
export async function createTrip(
  body: CreateTripInput,
  getToken: () => Promise<string | null>
): Promise<Trip> {
  return apiFetch<Trip>('/api/trips', {
    method: 'POST',
    body: JSON.stringify(body),
  }, getToken)
}

// POST create proposal
export async function createProposal(
  body: CreateProposalInput,
  getToken: () => Promise<string | null>
): Promise<Omit<Proposal, 'status'> & { status?: string; prpId?: string }> {
  return apiFetch('/api/proposals', {
    method: 'POST',
    body: JSON.stringify({
      itm_id: body.itmId,
      proposed_by_user_id: body.usrId || null,
      title: body.title,
      rationale: body.rationale,
      cost_delta: parseFloat(body.costDelta || '0') || 0,
      currency: body.currency || 'INR',
    }),
  }, getToken)
}

// GET all proposals + votes for a trip
export async function getTripProposals(
  trpId: string,
  getToken: () => Promise<string | null>
): Promise<TripProposalRecord[]> {
  return apiFetch<TripProposalRecord[]>(`/api/trips/${trpId}/proposals`, {}, getToken)
}

// POST cast vote
export async function castVote(
  body: CastVoteInput,
  getToken: () => Promise<string | null>
): Promise<any> {
  return apiFetch('/api/votes', {
    method: 'POST',
    body: JSON.stringify({
      prp_id: body.prpId,
      user_id: body.usrId,
      value: body.value,
      comment: body.comment,
    }),
  }, getToken)
}

// POST consensus reconcile (AI Concierge)
export async function reconcile(
  params: { prpId?: string; itmId?: string; usrId?: string } | string,
  getToken: () => Promise<string | null>
): Promise<ReconcileResult> {
  const payload =
    typeof params === 'string'
      ? { prp_id: params }
      : {
          prp_id: params.prpId || null,
          itm_id: params.itmId || null,
          user_id: params.usrId || null,
        }
  return apiFetch<ReconcileResult>('/api/consensus/reconcile', {
    method: 'POST',
    body: JSON.stringify(payload),
  }, getToken)
}

// POST accept/lock-in proposal
export async function acceptProposal(
  body: { itmId: string; proposalId: string; usrId?: string },
  getToken: () => Promise<string | null>
): Promise<{ status: string; itm_id: string; title: string }> {
  return apiFetch('/api/consensus/accept', {
    method: 'POST',
    body: JSON.stringify({
      itm_id: body.itmId,
      proposal_id: body.proposalId,
      user_id: body.usrId || null,
    }),
  }, getToken)
}

// GET branches for a slot
export async function getBranches(
  itmId: string,
  getToken: () => Promise<string | null>
): Promise<Branch[]> {
  return apiFetch<Branch[]>(`/api/items/${itmId}/branches`, {}, getToken)
}

// POST confirm branch
export async function confirmBranch(
  brcId: string,
  getToken: () => Promise<string | null>
): Promise<void> {
  return apiFetch<void>(`/api/branches/${brcId}/confirm`, {
    method: 'POST',
  }, getToken)
}

// POST modify branch — body: { comment: string }
export async function modifyBranch(
  brcId: string,
  comment: string,
  getToken: () => Promise<string | null>
): Promise<void> {
  return apiFetch<void>(`/api/branches/${brcId}/modify`, {
    method: 'POST',
    body: JSON.stringify({ comment }),
  }, getToken)
}

function normalizeChatMessage(raw: any): ChatMessage {
  return {
    msgId: raw.msgId || raw.messageId,
    trpId: raw.trpId || raw.tripId,
    usrId: raw.usrId || raw.userId,
    displayName: raw.displayName || raw.senderName || 'Member',
    text: raw.text ?? raw.content ?? '',
    sentAt: raw.sentAt || raw.createdAt || new Date().toISOString(),
    proposalId: raw.proposalId || raw.proposalRefId || undefined,
    replyTo: raw.replyTo || null,
    attachment: raw.attachment || null,
  }
}

export function resolveBackendUrl(path?: string | null): string {
  if (!path) return ''
  if (path.startsWith('http://') || path.startsWith('https://')) return path
  return `${BASE}${path.startsWith('/') ? path : `/${path}`}`
}

export async function uploadChatAttachment(
  trpId: string,
  file: File,
  getToken: () => Promise<string | null>
): Promise<ChatAttachment> {
  const formData = new FormData()
  formData.append('file', file)
  return apiFetch<ChatAttachment>(`/api/trips/${trpId}/chat/upload`, {
    method: 'POST',
    body: formData,
  }, getToken)
}

// GET chat messages
export async function getChatMessages(
  trpId: string,
  getToken: () => Promise<string | null>
): Promise<ChatMessage[]> {
  const rows = await apiFetch<any[]>(`/api/trips/${trpId}/chat`, {}, getToken)
  return Array.isArray(rows) ? rows.map(normalizeChatMessage) : []
}

// POST chat message
export async function sendChatMessage(
  body: SendMessageInput,
  getToken: () => Promise<string | null>
): Promise<ChatMessage> {
  const raw = await apiFetch<any>(`/api/trips/${body.trpId}/chat`, {
    method: 'POST',
    body: JSON.stringify({
      content: body.text,
      isProposal: false,
      replyToMessageId: body.replyToMessageId || null,
      replyToSender: body.replyToSender || null,
      replyToContent: body.replyToContent || null,
      attachment: body.attachment || null,
    }),
  }, getToken)
  return normalizeChatMessage(raw)
}

// POST propose chat message as plan
export async function proposeChatMessage(
  msgId: string,
  getToken: () => Promise<string | null>
): Promise<ProposeChatResult> {
  return apiFetch<ProposeChatResult>(`/api/messages/${msgId}/propose`, {
    method: 'POST',
  }, getToken)
}

// POST join request
export async function postJoinRequest(
  trpId: string,
  message: string = '',
  getToken: () => Promise<string | null>
): Promise<{ status: string; reqId?: string }> {
  return apiFetch<{ status: string; reqId?: string }>(`/api/trips/${trpId}/join-request`, {
    method: 'POST',
    body: JSON.stringify({ message }),
  }, getToken)
}

// GET my join status
export async function getMyJoinStatus(
  trpId: string,
  getToken: () => Promise<string | null>
): Promise<{ status: 'member' | 'pending' | 'rejected' | 'none'; role?: string }> {
  return apiFetch<{ status: 'member' | 'pending' | 'rejected' | 'none'; role?: string }>(
    `/api/trips/${trpId}/my-join-status`,
    {},
    getToken
  )
}

// GET pending join requests (for owner)
export async function getJoinRequests(
  trpId: string,
  getToken: () => Promise<string | null>
): Promise<Array<{ requestId: string; userId: string; displayName?: string; message?: string; status: string; createdAt?: string }>> {
  return apiFetch(`/api/trips/${trpId}/join-requests`, {}, getToken)
}

// POST approve join request
export async function approveJoinRequest(
  trpId: string,
  reqId: string,
  getToken: () => Promise<string | null>
): Promise<void> {
  return apiFetch(`/api/trips/${trpId}/join-requests/${reqId}/approve`, {
    method: 'POST',
  }, getToken)
}

// POST reject join request
export async function rejectJoinRequest(
  trpId: string,
  reqId: string,
  getToken: () => Promise<string | null>
): Promise<void> {
  return apiFetch(`/api/trips/${trpId}/join-requests/${reqId}/reject`, {
    method: 'POST',
  }, getToken)
}

// POST save itinerary (Phase 2)
export async function saveItinerary(
  trpId: string,
  items: any[],
  expectedVersion: number = 1,
  getToken: () => Promise<string | null>
): Promise<any> {
  return apiFetch(`/api/trips/${trpId}/itinerary`, {
    method: 'POST',
    body: JSON.stringify({ items, expectedVersion }),
  }, getToken)
}

// POST auth preferences
export async function updateAuthPreferences(
  data: { age: number; languages: string[]; interests: string[]; pace: string },
  getToken: () => Promise<string | null>
): Promise<{ success: boolean; ageGroup?: string }> {
  return apiFetch('/api/auth/preferences', {
    method: 'POST',
    body: JSON.stringify(data),
  }, getToken)
}

// PATCH auth profile
export async function updateProfile(
  data: { displayName?: string; travelStyle?: string; budgetBand?: string; homeCityId?: string },
  getToken: () => Promise<string | null>
): Promise<any> {
  return apiFetch('/api/auth/profile', {
    method: 'PATCH',
    body: JSON.stringify(data),
  }, getToken)
}

// GET auth profile & preferences (/api/auth/me)
export async function getMe(getToken: () => Promise<string | null>): Promise<any> {
  return apiFetch('/api/auth/me', {}, getToken)
}

// POST generate or regenerate invite code for a trip
export async function generateInviteCode(
  trpId: string,
  getToken: () => Promise<string | null>
): Promise<{ inviteCode: string; expiresAt?: string }> {
  return apiFetch<{ inviteCode: string; expiresAt?: string }>(`/api/trips/${trpId}/invite-code`, {
    method: 'POST',
  }, getToken)
}

// POST join trip by code
export async function joinByCode(
  code: string,
  message: string = '',
  getToken: () => Promise<string | null>
): Promise<{ status: string; tripId: string; autoApproved?: boolean; requestId?: string }> {
  return apiFetch<{ status: string; tripId: string; autoApproved?: boolean; requestId?: string }>('/api/trips/join-by-code', {
    method: 'POST',
    body: JSON.stringify({ code, message }),
  }, getToken)
}

// GET discover public trips preview
export async function getDiscoverTrips(getToken: () => Promise<string | null>): Promise<Trip[]> {
  return apiFetch<Trip[]>('/api/trips/discover', {}, getToken)
}

// POST register user directly to DB
export async function registerUser(data: {
  displayName: string
  email: string
  password?: string
  age?: number
  languages?: string[]
  interests?: string[]
  pace?: string
}): Promise<any> {
  return apiFetch('/api/auth/register', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

// POST login user directly from DB
export async function loginUser(data: { email: string; password?: string }): Promise<any> {
  return apiFetch('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

export interface DemoAccount {
  usrId: string
  displayName: string
  email: string
}

// GET seeded/demo accounts for local account switching
export async function getDemoAccounts(): Promise<DemoAccount[]> {
  return apiFetch<DemoAccount[]>('/api/auth/demo-accounts')
}

// POST local Google fallback sign-in / auto-provision by email
export async function googleLocalLogin(data: {
  email: string
  displayName?: string
}): Promise<{ usrId: string; email: string; displayName: string; isNew: boolean }> {
  return apiFetch('/api/auth/google-local', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

// POST face registration
export async function registerFace(
  formData: FormData,
  getToken?: () => Promise<string | null>
): Promise<any> {
  return apiFetch('/api/face/register', {
    method: 'POST',
    body: formData,
  }, getToken)
}

// GET user face status
export async function getFaceStatus(
  usrId: string,
  getToken?: () => Promise<string | null>
): Promise<{ registered: boolean; status?: string; details?: any }> {
  return apiFetch<{ registered: boolean; status?: string; details?: any }>(
    `/api/face/status/${usrId}`,
    {},
    getToken
  ).catch(() => ({ registered: false }))
}

// GET trip memories boards
export async function getMemoriesBoards(
  trpId: string,
  usrId?: string,
  getToken?: () => Promise<string | null>
): Promise<any> {
  const query = usrId ? `?usrId=${encodeURIComponent(usrId)}` : ''
  return apiFetch(`/api/photos/memories/${trpId}${query}`, {}, getToken).catch(() => ({
    boards: { all: [], my: [], folders: {} },
  }))
}

// GET trip photos
export async function getTripPhotos(
  trpId: string,
  folder?: string,
  taggedUserId?: string,
  getToken?: () => Promise<string | null>
): Promise<any[]> {
  const params = new URLSearchParams()
  if (folder) params.append('folder', folder)
  if (taggedUserId) params.append('taggedUserId', taggedUserId)
  const queryString = params.toString() ? `?${params.toString()}` : ''
  return apiFetch<any[]>(`/api/photos/${trpId}${queryString}`, {}, getToken).catch(() => [])
}

// POST upload trip photo
export async function uploadTripPhoto(
  formData: FormData,
  getToken?: () => Promise<string | null>
): Promise<any> {
  return apiFetch('/api/photos', {
    method: 'POST',
    body: formData,
  }, getToken)
}

// PATCH update trip details
export async function updateTrip(
  trpId: string,
  updates: Record<string, any>,
  getToken?: () => Promise<string | null>
): Promise<any> {
  return apiFetch(`/api/trips/${trpId}`, {
    method: 'PATCH',
    body: JSON.stringify(updates),
  }, getToken)
}

// POST exit trip (leaves membership; transfers ownership or deletes if sole member)
export async function exitTrip(
  trpId: string,
  getToken?: () => Promise<string | null>
): Promise<{ status: string; tripId: string; deletedTrip?: boolean }> {
  return apiFetch(`/api/trips/${trpId}/exit`, {
    method: 'POST',
  }, getToken)
}

// DELETE trip permanently (owner only)
export async function deleteTrip(
  trpId: string,
  getToken?: () => Promise<string | null>
): Promise<{ status: string; tripId: string }> {
  return apiFetch(`/api/trips/${trpId}`, {
    method: 'DELETE',
  }, getToken)
}
