import React, { useState, useRef, useEffect } from 'react'
import { useParams } from 'react-router-dom'
import { PageWrapper } from '../components/layout/PageWrapper'
import { Button } from '../components/ui/Button'
import { Input } from '../components/ui/Input'
import { Modal } from '../components/ui/Modal'
import { useAuthContext } from '../context/AuthContext'
import { useTripContext } from '../context/TripContext'
import {
  getChatMessages,
  sendChatMessage,
  uploadChatAttachment,
  resolveBackendUrl,
  getTrip,
  type ChatMessage,
  type ChatAttachment,
} from '../lib/api'
import {
  Paperclip,
  Send,
  Reply,
  X,
  FileText,
  Download,
  Image as ImageIcon,
  Camera,
  Headphones,
  User as UserIcon,
  BarChart2,
  Calendar,
} from 'lucide-react'

const formatMessageTime = (iso?: string): string => {
  if (!iso) return ''
  const normalized = iso.includes('T') ? iso : iso.replace(' ', 'T') + 'Z'
  const date = new Date(normalized)
  if (isNaN(date.getTime())) return ''
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

const formatFileSize = (bytes?: number | null): string => {
  if (!bytes || bytes <= 0) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

const isImageAttachment = (att?: ChatAttachment | null): boolean => {
  if (!att) return false
  if (att.mimeType && att.mimeType.startsWith('image/')) return true
  return /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(att.fileName || att.fileUrl || '')
}

const isVideoAttachment = (att?: ChatAttachment | null): boolean => {
  if (!att) return false
  if (att.mimeType && att.mimeType.startsWith('video/')) return true
  return /\.(mp4|webm|mov|m4v|ogg)$/i.test(att.fileName || att.fileUrl || '')
}

const isAudioAttachment = (att?: ChatAttachment | null): boolean => {
  if (!att) return false
  if (att.mimeType && att.mimeType.startsWith('audio/')) return true
  return /\.(mp3|wav|ogg|m4a|aac|flac)$/i.test(att.fileName || att.fileUrl || '')
}

type ParsedCard =
  | { kind: 'contact'; name: string; info: string }
  | { kind: 'poll'; question: string; options: string[] }
  | { kind: 'event'; title: string; when: string; where: string }
  | null

const CARD_PREFIX = '[[WM_CARD]]'

const parseRichCard = (text?: string): ParsedCard => {
  if (!text || !text.startsWith(CARD_PREFIX)) return null
  try {
    return JSON.parse(text.slice(CARD_PREFIX.length)) as ParsedCard
  } catch {
    return null
  }
}

const getReadablePreview = (text?: string, fallbackName?: string): string => {
  const card = parseRichCard(text)
  if (card?.kind === 'contact') return `👤 Contact: ${card.name}`
  if (card?.kind === 'poll') return `📊 Poll: ${card.question}`
  if (card?.kind === 'event') return `📅 Event: ${card.title}`
  return text || fallbackName || 'Attachment'
}

export const TripChatScreen: React.FC = () => {
  const { trpId = 'trp_goa_2026' } = useParams()
  const { currentUser, getToken } = useAuthContext()
  const { trip, setTrip, addToast } = useTripContext()

  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [isLoading, setIsLoading] = useState(true)
  const [inputText, setInputText] = useState('')
  const [isSending, setIsSending] = useState(false)
  const [replyingTo, setReplyingTo] = useState<ChatMessage | null>(null)
  const [highlightedMsgId, setHighlightedMsgId] = useState<string | null>(null)
  const [pendingAttachment, setPendingAttachment] = useState<ChatAttachment | null>(null)
  const [isUploading, setIsUploading] = useState(false)
  const [isAttachMenuOpen, setIsAttachMenuOpen] = useState(false)

  // Modal states for interactive menu actions
  const [isCameraOpen, setIsCameraOpen] = useState(false)
  const [cameraError, setCameraError] = useState<string | null>(null)
  const [isContactOpen, setIsContactOpen] = useState(false)
  const [contactName, setContactName] = useState('')
  const [contactInfo, setContactInfo] = useState('')
  const [isPollOpen, setIsPollOpen] = useState(false)
  const [pollQuestion, setPollQuestion] = useState('')
  const [pollOptions, setPollOptions] = useState<string[]>(['', ''])
  const [pollVotes, setPollVotes] = useState<Record<string, number>>({})
  const [isEventOpen, setIsEventOpen] = useState(false)
  const [eventTitle, setEventTitle] = useState('')
  const [eventWhen, setEventWhen] = useState('')
  const [eventWhere, setEventWhere] = useState('')

  const messagesEndRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const attachMenuRef = useRef<HTMLDivElement>(null)
  const docInputRef = useRef<HTMLInputElement>(null)
  const mediaInputRef = useRef<HTMLInputElement>(null)
  const audioInputRef = useRef<HTMLInputElement>(null)
  const cameraFallbackRef = useRef<HTMLInputElement>(null)
  const videoRef = useRef<HTMLVideoElement>(null)
  const cameraStreamRef = useRef<MediaStream | null>(null)
  const messageRefs = useRef<Record<string, HTMLDivElement | null>>({})

  useEffect(() => {
    if (!trpId) return
    if (!trip || trip.trpId !== trpId) {
      getTrip(trpId, getToken)
        .then((t) => t && setTrip(t))
        .catch(() => null)
    }
  }, [trpId, trip, setTrip, getToken])

  useEffect(() => {
    if (!trpId) return
    let mounted = true
    setIsLoading(true)
    getChatMessages(trpId, getToken)
      .then((data) => {
        if (mounted) setMessages(data || [])
      })
      .catch(() => {
        if (mounted) addToast('Could not load trip chat history', 'conflict')
      })
      .finally(() => {
        if (mounted) setIsLoading(false)
      })
    return () => {
      mounted = false
    }
  }, [trpId, getToken, addToast])

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages.length])

  // Close attachment popover when clicking outside or pressing Escape
  useEffect(() => {
    if (!isAttachMenuOpen) return
    const handleOutside = (e: MouseEvent) => {
      if (attachMenuRef.current && !attachMenuRef.current.contains(e.target as Node)) {
        setIsAttachMenuOpen(false)
      }
    }
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setIsAttachMenuOpen(false)
    }
    document.addEventListener('mousedown', handleOutside)
    document.addEventListener('keydown', handleKey)
    return () => {
      document.removeEventListener('mousedown', handleOutside)
      document.removeEventListener('keydown', handleKey)
    }
  }, [isAttachMenuOpen])

  // Manage live webcam preview stream when Camera modal opens/closes
  useEffect(() => {
    if (!isCameraOpen) {
      if (cameraStreamRef.current) {
        cameraStreamRef.current.getTracks().forEach((t) => t.stop())
        cameraStreamRef.current = null
      }
      setCameraError(null)
      return
    }
    let cancelled = false
    if (!navigator.mediaDevices?.getUserMedia) {
      setCameraError('Camera stream unavailable in this browser. Pick an image below.')
      return
    }
    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: 'environment' } })
      .then((stream) => {
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop())
          return
        }
        cameraStreamRef.current = stream
        if (videoRef.current) {
          videoRef.current.srcObject = stream
        }
      })
      .catch(() => {
        if (!cancelled) {
          setCameraError('Camera permission unavailable. Use the button below to take or choose a photo.')
        }
      })
    return () => {
      cancelled = true
      if (cameraStreamRef.current) {
        cameraStreamRef.current.getTracks().forEach((t) => t.stop())
        cameraStreamRef.current = null
      }
    }
  }, [isCameraOpen])

  const handleSelectReply = (msg: ChatMessage) => {
    setReplyingTo(msg)
    setTimeout(() => inputRef.current?.focus(), 0)
  }

  const handleJumpToMessage = (targetId: string) => {
    const el = messageRefs.current[targetId]
    if (!el) return
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    setHighlightedMsgId(targetId)
    setTimeout(() => setHighlightedMsgId((prev) => (prev === targetId ? null : prev)), 1500)
  }

  const uploadSelectedFile = async (file: File) => {
    if (!trpId) return
    setIsAttachMenuOpen(false)
    setIsUploading(true)
    try {
      const uploaded = await uploadChatAttachment(trpId, file, getToken)
      setPendingAttachment(uploaded)
      setTimeout(() => inputRef.current?.focus(), 0)
    } catch (err: any) {
      addToast(err?.message || 'Failed to upload file', 'conflict')
    } finally {
      setIsUploading(false)
    }
  }

  const handleFileAttach = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    await uploadSelectedFile(file)
  }

  const handleCapturePhoto = async () => {
    const video = videoRef.current
    if (!video || !video.videoWidth || !video.videoHeight) return
    const canvas = document.createElement('canvas')
    canvas.width = video.videoWidth
    canvas.height = video.videoHeight
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height)
    canvas.toBlob(async (blob) => {
      if (!blob) return
      const capturedFile = new File([blob], `camera_${Date.now()}.jpg`, { type: 'image/jpeg' })
      setIsCameraOpen(false)
      await uploadSelectedFile(capturedFile)
    }, 'image/jpeg', 0.9)
  }

  const sendStructuredMessage = async (payloadText: string) => {
    if (!payloadText.trim() || isSending) return
    const activeReply = replyingTo
    const replySnippet = activeReply
      ? getReadablePreview(activeReply.text, activeReply.attachment?.fileName)
      : ''
    const tempId = `temp_${Date.now()}`
    const optimisticMsg: ChatMessage = {
      msgId: tempId,
      trpId,
      usrId: currentUser?.usrId || 'usr_me',
      displayName: currentUser?.displayName || 'You',
      text: payloadText,
      sentAt: new Date().toISOString(),
      replyTo: activeReply
        ? {
            messageId: activeReply.msgId,
            senderName: activeReply.displayName,
            content: replySnippet,
          }
        : null,
    }
    setMessages((prev) => [...prev, optimisticMsg])
    setReplyingTo(null)
    setIsSending(true)
    try {
      const saved = await sendChatMessage(
        {
          trpId,
          text: payloadText,
          replyToMessageId: activeReply?.msgId,
          replyToSender: activeReply?.displayName,
          replyToContent: replySnippet || undefined,
        },
        getToken
      )
      setMessages((prev) => prev.map((m) => (m.msgId === tempId ? saved : m)))
    } catch (err: any) {
      setMessages((prev) => prev.filter((m) => m.msgId !== tempId))
      addToast(err?.message || 'Failed to send card', 'conflict')
    } finally {
      setIsSending(false)
    }
  }

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanText = inputText.trim()
    if ((!cleanText && !pendingAttachment) || isSending || isUploading) return

    const activeReply = replyingTo
    const activeAttachment = pendingAttachment
    const replySnippet = activeReply
      ? getReadablePreview(activeReply.text, activeReply.attachment?.fileName)
      : ''
    const tempId = `temp_${Date.now()}`
    const optimisticMsg: ChatMessage = {
      msgId: tempId,
      trpId,
      usrId: currentUser?.usrId || 'usr_me',
      displayName: currentUser?.displayName || 'You',
      text: cleanText,
      sentAt: new Date().toISOString(),
      replyTo: activeReply
        ? {
            messageId: activeReply.msgId,
            senderName: activeReply.displayName,
            content: replySnippet,
          }
        : null,
      attachment: activeAttachment || null,
    }

    setMessages((prev) => [...prev, optimisticMsg])
    setInputText('')
    setReplyingTo(null)
    setPendingAttachment(null)
    setIsSending(true)

    try {
      const saved = await sendChatMessage(
        {
          trpId,
          text: cleanText,
          replyToMessageId: activeReply?.msgId,
          replyToSender: activeReply?.displayName,
          replyToContent: replySnippet || undefined,
          attachment: activeAttachment,
        },
        getToken
      )
      setMessages((prev) => prev.map((m) => (m.msgId === tempId ? saved : m)))
    } catch (err: any) {
      setMessages((prev) => prev.filter((m) => m.msgId !== tempId))
      setInputText(cleanText)
      setReplyingTo(activeReply)
      setPendingAttachment(activeAttachment)
      addToast(err?.message || 'Failed to send message', 'conflict')
    } finally {
      setIsSending(false)
    }
  }

  const tripTitle = trip?.title || 'Trip Chat'
  const dateLabel =
    trip?.startDate && trip?.endDate ? `${trip.startDate} to ${trip.endDate}` : 'Group Discussion'
  const memberCount = trip?.members?.length || 1

  return (
    <PageWrapper trpId={trpId} tripTitle={tripTitle}>
      <div className="flex flex-col gap-4 max-w-4xl mx-auto h-[calc(100vh-160px)]">
        {/* Header Title */}
        <div className="text-center flex flex-col gap-1">
          <h1 className="font-serif text-3xl font-bold text-ink">{tripTitle}</h1>
          <p className="font-mono text-xs text-slate">
            {dateLabel} • {memberCount} {memberCount === 1 ? 'member' : 'members'}
          </p>
        </div>

        {/* Message Stream */}
        <div className="flex-1 bg-card border border-slate-light rounded-[12px] p-6 overflow-y-auto flex flex-col gap-4 shadow-xs">
          <div className="text-center font-mono text-[10px] text-slate uppercase tracking-wider my-1">
            TRIP CHAT HISTORY
          </div>

          {isLoading ? (
            <div className="text-center font-mono text-xs text-slate py-12 animate-pulse">
              Loading chat messages...
            </div>
          ) : messages.length === 0 ? (
            <div className="text-center font-sans text-xs text-slate py-12 border border-dashed border-slate-light rounded-[10px] my-auto">
              <p className="font-serif font-bold text-base text-ink mb-1">No messages yet</p>
              <p>Start the conversation with your trip companions below.</p>
            </div>
          ) : (
            messages.map((msg) => {
              const isMe = Boolean(currentUser?.usrId && msg.usrId === currentUser.usrId)
              const isHighlighted = highlightedMsgId === msg.msgId

              return (
                <div
                  key={msg.msgId}
                  ref={(el) => {
                    messageRefs.current[msg.msgId] = el
                  }}
                  className={`flex flex-col gap-1 max-w-lg group transition-all rounded-[12px] ${
                    isMe ? 'self-end items-end' : 'self-start items-start'
                  } ${isHighlighted ? 'ring-2 ring-route/60 bg-route/5 p-1.5' : ''}`}
                >
                  <div className="flex items-center gap-2 px-1 font-mono text-[11px] text-slate">
                    <span className="font-bold text-ink">{isMe ? 'You' : msg.displayName}</span>
                    <span>{formatMessageTime(msg.sentAt)}</span>
                  </div>

                  <div className={`flex items-center gap-1.5 ${isMe ? 'flex-row-reverse' : 'flex-row'}`}>
                    <div
                      className={`p-3.5 rounded-[12px] text-sm font-sans flex flex-col gap-2 ${
                        isMe
                          ? 'bg-route text-card rounded-tr-none shadow-xs font-medium'
                          : 'bg-paper border border-slate-light text-ink rounded-tl-none shadow-xs'
                      }`}
                    >
                      {msg.replyTo && (
                        <button
                          type="button"
                          onClick={() => handleJumpToMessage(msg.replyTo!.messageId)}
                          className={`text-left px-2.5 py-1.5 rounded-[6px] border-l-4 text-xs transition-opacity hover:opacity-90 ${
                            isMe
                              ? 'bg-black/15 border-white/80 text-white'
                              : 'bg-card border-route text-ink'
                          }`}
                        >
                          <div className="font-mono text-[10px] font-bold opacity-90">
                            {msg.replyTo.senderName}
                          </div>
                          <div className="truncate max-w-[260px] opacity-85">
                            {getReadablePreview(msg.replyTo.content)}
                          </div>
                        </button>
                      )}
                      {msg.attachment && (
                        isImageAttachment(msg.attachment) ? (
                          <a
                            href={resolveBackendUrl(msg.attachment.fileUrl)}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="block rounded-[8px] overflow-hidden border border-black/10 max-w-[260px]"
                          >
                            <img
                              src={resolveBackendUrl(msg.attachment.fileUrl)}
                              alt={msg.attachment.fileName}
                              className="w-full max-h-[220px] object-cover hover:opacity-95 transition-opacity"
                            />
                            <div className={`px-2.5 py-1 text-[11px] font-mono truncate flex items-center justify-between gap-2 ${isMe ? 'bg-black/15 text-white' : 'bg-card text-slate'}`}>
                              <span className="truncate">{msg.attachment.fileName}</span>
                              {msg.attachment.fileSize ? <span>{formatFileSize(msg.attachment.fileSize)}</span> : null}
                            </div>
                          </a>
                        ) : isVideoAttachment(msg.attachment) ? (
                          <div className="rounded-[8px] overflow-hidden border border-black/10 max-w-[280px] bg-black/10">
                            <video
                              controls
                              src={resolveBackendUrl(msg.attachment.fileUrl)}
                              className="w-full max-h-[220px]"
                            />
                            <div className={`px-2.5 py-1 text-[11px] font-mono truncate flex items-center justify-between gap-2 ${isMe ? 'bg-black/15 text-white' : 'bg-card text-slate'}`}>
                              <span className="truncate">{msg.attachment.fileName}</span>
                              {msg.attachment.fileSize ? <span>{formatFileSize(msg.attachment.fileSize)}</span> : null}
                            </div>
                          </div>
                        ) : isAudioAttachment(msg.attachment) ? (
                          <div className={`rounded-[8px] p-2.5 border min-w-[230px] flex flex-col gap-1.5 ${isMe ? 'bg-black/15 border-white/25' : 'bg-card border-slate-light'}`}>
                            <div className="flex items-center gap-2 text-[11px] font-mono font-bold truncate">
                              <Headphones className="w-3.5 h-3.5 shrink-0" />
                              <span className="truncate">{msg.attachment.fileName}</span>
                            </div>
                            <audio controls src={resolveBackendUrl(msg.attachment.fileUrl)} className="w-full h-8" />
                          </div>
                        ) : (
                          <a
                            href={resolveBackendUrl(msg.attachment.fileUrl)}
                            target="_blank"
                            rel="noopener noreferrer"
                            download={msg.attachment.fileName}
                            className={`flex items-center gap-2.5 px-3 py-2 rounded-[8px] border text-xs transition-opacity hover:opacity-90 ${
                              isMe
                                ? 'bg-black/15 border-white/25 text-white'
                                : 'bg-card border-slate-light text-ink'
                            }`}
                          >
                            <FileText className="w-4 h-4 shrink-0" />
                            <div className="min-w-0 flex-1">
                              <div className="font-mono text-[11px] font-bold truncate max-w-[210px]">
                                {msg.attachment.fileName}
                              </div>
                              {msg.attachment.fileSize ? (
                                <div className="text-[10px] opacity-80">{formatFileSize(msg.attachment.fileSize)}</div>
                              ) : null}
                            </div>
                            <Download className="w-3.5 h-3.5 shrink-0 opacity-85" />
                          </a>
                        )
                      )}
                      {(() => {
                        const card = parseRichCard(msg.text)
                        if (card?.kind === 'contact') {
                          return (
                            <div className={`rounded-[8px] p-2.5 border min-w-[210px] flex items-center gap-2.5 ${isMe ? 'bg-black/15 border-white/25 text-white' : 'bg-card border-slate-light text-ink'}`}>
                              <div className="w-8 h-8 rounded-full bg-sky-500/20 text-sky-600 flex items-center justify-center shrink-0">
                                <UserIcon className="w-4 h-4" />
                              </div>
                              <div className="min-w-0">
                                <div className="font-bold text-xs truncate">{card.name}</div>
                                <div className="font-mono text-[11px] opacity-85 truncate">{card.info}</div>
                              </div>
                            </div>
                          )
                        }
                        if (card?.kind === 'event') {
                          return (
                            <div className={`rounded-[8px] p-2.5 border min-w-[220px] flex items-start gap-2.5 ${isMe ? 'bg-black/15 border-white/25 text-white' : 'bg-card border-slate-light text-ink'}`}>
                              <div className="w-8 h-8 rounded-[8px] bg-pink-500/20 text-pink-600 flex items-center justify-center shrink-0 mt-0.5">
                                <Calendar className="w-4 h-4" />
                              </div>
                              <div className="min-w-0">
                                <div className="font-bold text-xs">{card.title}</div>
                                {card.when && <div className="font-mono text-[11px] opacity-85">{card.when}</div>}
                                {card.where && <div className="text-[11px] opacity-85">{card.where}</div>}
                              </div>
                            </div>
                          )
                        }
                        if (card?.kind === 'poll') {
                          return (
                            <div className={`rounded-[8px] p-3 border min-w-[230px] flex flex-col gap-2 ${isMe ? 'bg-black/15 border-white/25 text-white' : 'bg-card border-slate-light text-ink'}`}>
                              <div className="flex items-center gap-1.5 font-bold text-xs">
                                <BarChart2 className="w-3.5 h-3.5 text-amber-400 shrink-0" />
                                <span>{card.question}</span>
                              </div>
                              <div className="flex flex-col gap-1.5">
                                {card.options.map((opt, idx) => {
                                  const key = `${msg.msgId}_${idx}`
                                  const isPicked = pollVotes[msg.msgId] === idx
                                  return (
                                    <button
                                      key={key}
                                      type="button"
                                      onClick={() => setPollVotes((prev) => ({ ...prev, [msg.msgId]: idx }))}
                                      className={`text-left px-2.5 py-1.5 rounded-[6px] text-xs border transition-all flex items-center justify-between ${
                                        isPicked
                                          ? 'bg-emerald-500/25 border-emerald-400 font-semibold'
                                          : isMe
                                            ? 'bg-white/10 border-white/20 hover:bg-white/20'
                                            : 'bg-paper border-slate-light hover:border-route'
                                      }`}
                                    >
                                      <span>{opt}</span>
                                      {isPicked && <span className="font-mono text-[10px]">✓ Voted</span>}
                                    </button>
                                  )
                                })}
                              </div>
                            </div>
                          )
                        }
                        return msg.text ? <span className="whitespace-pre-wrap break-words">{msg.text}</span> : null
                      })()}
                    </div>

                    <button
                      type="button"
                      onClick={() => handleSelectReply(msg)}
                      title="Reply to message"
                      aria-label={`Reply to ${msg.displayName}`}
                      className="p-1.5 rounded-full text-slate hover:text-route hover:bg-paper opacity-70 sm:opacity-0 sm:group-hover:opacity-100 focus:opacity-100 transition-opacity shrink-0"
                    >
                      <Reply className="w-4 h-4" />
                    </button>
                  </div>
                </div>
              )
            })
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Composer Bar with Optional WhatsApp-style Reply Preview */}
        <div className="flex flex-col gap-1.5">
          {replyingTo && (
            <div className="bg-card border border-slate-light border-l-4 border-l-route rounded-[10px] px-3.5 py-2 flex items-center justify-between gap-3 shadow-xs">
              <div className="min-w-0 flex-1">
                <div className="text-[11px] font-mono font-bold text-route">
                  Replying to {replyingTo.usrId === currentUser?.usrId ? 'You' : replyingTo.displayName}
                </div>
                <div className="text-xs font-sans text-slate truncate">
                  {getReadablePreview(replyingTo.text, replyingTo.attachment?.fileName)}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setReplyingTo(null)}
                aria-label="Cancel reply"
                className="p-1 text-slate hover:text-ink rounded-full"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )}

          {(isUploading || pendingAttachment) && (
            <div className="bg-card border border-slate-light rounded-[10px] px-3.5 py-2 flex items-center justify-between gap-3 shadow-xs">
              {isUploading ? (
                <span className="text-xs font-mono text-slate animate-pulse">
                  Uploading attachment...
                </span>
              ) : pendingAttachment ? (
                <div className="flex items-center gap-2.5 min-w-0 flex-1">
                  {isImageAttachment(pendingAttachment) ? (
                    <img
                      src={resolveBackendUrl(pendingAttachment.fileUrl)}
                      alt={pendingAttachment.fileName}
                      className="w-10 h-10 rounded-[6px] object-cover border border-slate-light shrink-0"
                    />
                  ) : (
                    <div className="w-9 h-9 rounded-[6px] bg-paper border border-slate-light flex items-center justify-center text-route shrink-0">
                      <FileText className="w-4 h-4" />
                    </div>
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="text-xs font-mono font-bold text-ink truncate">
                      {pendingAttachment.fileName}
                    </div>
                    <div className="text-[10px] font-mono text-slate">
                      Ready to send {pendingAttachment.fileSize ? `• ${formatFileSize(pendingAttachment.fileSize)}` : ''}
                    </div>
                  </div>
                </div>
              ) : null}
              {!isUploading && pendingAttachment && (
                <button
                  type="button"
                  onClick={() => setPendingAttachment(null)}
                  aria-label="Remove attachment"
                  className="p-1 text-slate hover:text-ink rounded-full"
                >
                  <X className="w-4 h-4" />
                </button>
              )}
            </div>
          )}

          {/* Dedicated Hidden Inputs for Each File Category */}
          <input
            ref={docInputRef}
            type="file"
            accept=".pdf,.doc,.docx,.txt,.csv,.xlsx,.xls,.ppt,.pptx,.zip"
            onChange={handleFileAttach}
            className="hidden"
          />
          <input
            ref={mediaInputRef}
            type="file"
            accept="image/*,video/*"
            onChange={handleFileAttach}
            className="hidden"
          />
          <input
            ref={audioInputRef}
            type="file"
            accept="audio/*"
            onChange={handleFileAttach}
            className="hidden"
          />
          <input
            ref={cameraFallbackRef}
            type="file"
            accept="image/*"
            capture="environment"
            onChange={(e) => {
              setIsCameraOpen(false)
              handleFileAttach(e)
            }}
            className="hidden"
          />

          <div ref={attachMenuRef} className="relative">
            {/* WhatsApp-style Attachment Menu Popover */}
            {isAttachMenuOpen && (
              <div className="absolute bottom-full left-0 mb-2 w-56 bg-card border border-slate-light rounded-[16px] shadow-xl py-2 z-30 flex flex-col">
                <button
                  type="button"
                  onClick={() => docInputRef.current?.click()}
                  className="px-4 py-2.5 flex items-center gap-3 hover:bg-paper text-left transition-colors"
                >
                  <span className="w-7 h-7 rounded-lg bg-indigo-50 text-indigo-600 flex items-center justify-center shrink-0">
                    <FileText className="w-4 h-4" />
                  </span>
                  <span className="font-sans text-sm text-ink font-medium">Document</span>
                </button>

                <button
                  type="button"
                  onClick={() => mediaInputRef.current?.click()}
                  className="px-4 py-2.5 flex items-center gap-3 hover:bg-paper text-left transition-colors"
                >
                  <span className="w-7 h-7 rounded-lg bg-blue-50 text-blue-600 flex items-center justify-center shrink-0">
                    <ImageIcon className="w-4 h-4" />
                  </span>
                  <span className="font-sans text-sm text-ink font-medium">Photos &amp; videos</span>
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setIsAttachMenuOpen(false)
                    setIsCameraOpen(true)
                  }}
                  className="px-4 py-2.5 flex items-center gap-3 hover:bg-paper text-left transition-colors"
                >
                  <span className="w-7 h-7 rounded-lg bg-rose-50 text-rose-600 flex items-center justify-center shrink-0">
                    <Camera className="w-4 h-4" />
                  </span>
                  <span className="font-sans text-sm text-ink font-medium">Camera</span>
                </button>

                <button
                  type="button"
                  onClick={() => audioInputRef.current?.click()}
                  className="px-4 py-2.5 flex items-center gap-3 hover:bg-paper text-left transition-colors"
                >
                  <span className="w-7 h-7 rounded-lg bg-orange-50 text-orange-600 flex items-center justify-center shrink-0">
                    <Headphones className="w-4 h-4" />
                  </span>
                  <span className="font-sans text-sm text-ink font-medium">Audio</span>
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setIsAttachMenuOpen(false)
                    setIsContactOpen(true)
                  }}
                  className="px-4 py-2.5 flex items-center gap-3 hover:bg-paper text-left transition-colors"
                >
                  <span className="w-7 h-7 rounded-lg bg-sky-50 text-sky-600 flex items-center justify-center shrink-0">
                    <UserIcon className="w-4 h-4" />
                  </span>
                  <span className="font-sans text-sm text-ink font-medium">Contact</span>
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setIsAttachMenuOpen(false)
                    setIsPollOpen(true)
                  }}
                  className="px-4 py-2.5 flex items-center gap-3 hover:bg-paper text-left transition-colors"
                >
                  <span className="w-7 h-7 rounded-lg bg-amber-50 text-amber-600 flex items-center justify-center shrink-0">
                    <BarChart2 className="w-4 h-4" />
                  </span>
                  <span className="font-sans text-sm text-ink font-medium">Poll</span>
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setIsAttachMenuOpen(false)
                    setIsEventOpen(true)
                  }}
                  className="px-4 py-2.5 flex items-center gap-3 hover:bg-paper text-left transition-colors"
                >
                  <span className="w-7 h-7 rounded-lg bg-pink-50 text-pink-600 flex items-center justify-center shrink-0">
                    <Calendar className="w-4 h-4" />
                  </span>
                  <span className="font-sans text-sm text-ink font-medium">Event</span>
                </button>
              </div>
            )}

            <form
              onSubmit={handleSend}
              className="bg-card border border-slate-light p-2.5 rounded-[12px] flex items-center gap-3 shadow-xs"
            >
              <button
                type="button"
                onClick={() => setIsAttachMenuOpen((prev) => !prev)}
                disabled={isUploading}
                className={`p-2 rounded-full transition-colors disabled:opacity-50 ${
                  isAttachMenuOpen
                    ? 'bg-route/10 text-route'
                    : 'text-slate hover:text-route hover:bg-paper'
                }`}
                title="Attach file, media, poll, or event"
                aria-label="Attach menu"
              >
                <Paperclip className="w-4 h-4" />
              </button>
              <input
                ref={inputRef}
                type="text"
                placeholder={
                  pendingAttachment
                    ? 'Add a caption (optional)...'
                    : replyingTo
                      ? 'Type your reply...'
                      : 'Type a message...'
                }
                value={inputText}
                onChange={(e) => setInputText(e.target.value)}
                className="flex-1 bg-transparent border-none outline-none text-sm text-ink font-sans px-2"
              />
              <Button
                type="submit"
                disabled={(!inputText.trim() && !pendingAttachment) || isSending || isUploading}
                className="rounded-[8px] px-3.5 py-2 min-h-[38px] flex items-center justify-center"
              >
                <Send className="w-4 h-4" />
              </Button>
            </form>
          </div>
        </div>
      </div>

      {/* Camera Modal */}
      {isCameraOpen && (
        <Modal isOpen={isCameraOpen} onClose={() => setIsCameraOpen(false)} title="Take a Photo">
          <div className="flex flex-col gap-4">
            {cameraError ? (
              <div className="p-4 rounded-[10px] bg-paper border border-slate-light text-xs font-sans text-slate text-center flex flex-col gap-3">
                <p>{cameraError}</p>
                <Button type="button" onClick={() => cameraFallbackRef.current?.click()} className="text-xs self-center">
                  Choose / Capture Image
                </Button>
              </div>
            ) : (
              <>
                <video
                  ref={videoRef}
                  autoPlay
                  playsInline
                  muted
                  className="w-full rounded-[10px] bg-black max-h-[300px] object-cover"
                />
                <div className="flex justify-end gap-2">
                  <Button type="button" variant="secondary" onClick={() => cameraFallbackRef.current?.click()} className="text-xs">
                    Choose File Instead
                  </Button>
                  <Button type="button" onClick={handleCapturePhoto} className="text-xs">
                    Capture &amp; Attach
                  </Button>
                </div>
              </>
            )}
          </div>
        </Modal>
      )}

      {/* Share Contact Modal */}
      {isContactOpen && (
        <Modal isOpen={isContactOpen} onClose={() => setIsContactOpen(false)} title="Share Contact">
          <div className="flex flex-col gap-4">
            {trip?.members && trip.members.length > 0 && (
              <div className="flex flex-col gap-1.5">
                <span className="font-mono text-[10px] text-slate uppercase font-bold">Trip Companions</span>
                <div className="flex flex-wrap gap-2">
                  {trip.members.map((m) => (
                    <button
                      key={m.usrId}
                      type="button"
                      onClick={async () => {
                        setIsContactOpen(false)
                        await sendStructuredMessage(
                          `${CARD_PREFIX}${JSON.stringify({ kind: 'contact', name: m.displayName, info: `Trip ${m.role}` })}`
                        )
                      }}
                      className="px-3 py-1.5 rounded-full bg-paper border border-slate-light hover:border-route text-xs font-sans text-ink"
                    >
                      👤 {m.displayName}
                    </button>
                  ))}
                </div>
              </div>
            )}
            <form
              onSubmit={async (e) => {
                e.preventDefault()
                if (!contactName.trim()) return
                const payload = `${CARD_PREFIX}${JSON.stringify({
                  kind: 'contact',
                  name: contactName.trim(),
                  info: contactInfo.trim() || 'Shared contact',
                })}`
                setContactName('')
                setContactInfo('')
                setIsContactOpen(false)
                await sendStructuredMessage(payload)
              }}
              className="flex flex-col gap-3"
            >
              <Input label="Name" value={contactName} onChange={(e) => setContactName(e.target.value)} placeholder="e.g. Driver Rajesh" required />
              <Input label="Phone or Note" value={contactInfo} onChange={(e) => setContactInfo(e.target.value)} placeholder="e.g. +91 98765 43210" />
              <div className="flex justify-end gap-2 pt-1">
                <Button type="button" variant="secondary" onClick={() => setIsContactOpen(false)} className="text-xs">Cancel</Button>
                <Button type="submit" disabled={!contactName.trim()} className="text-xs">Share Contact</Button>
              </div>
            </form>
          </div>
        </Modal>
      )}

      {/* Create Poll Modal */}
      {isPollOpen && (
        <Modal isOpen={isPollOpen} onClose={() => setIsPollOpen(false)} title="Create Chat Poll">
          <form
            onSubmit={async (e) => {
              e.preventDefault()
              const validOpts = pollOptions.map((o) => o.trim()).filter(Boolean)
              if (!pollQuestion.trim() || validOpts.length < 2) return
              const payload = `${CARD_PREFIX}${JSON.stringify({
                kind: 'poll',
                question: pollQuestion.trim(),
                options: validOpts,
              })}`
              setPollQuestion('')
              setPollOptions(['', ''])
              setIsPollOpen(false)
              await sendStructuredMessage(payload)
            }}
            className="flex flex-col gap-3"
          >
            <Input label="Question" value={pollQuestion} onChange={(e) => setPollQuestion(e.target.value)} placeholder="Where should we eat tonight?" required />
            {pollOptions.map((opt, idx) => (
              <Input
                key={idx}
                label={`Option ${idx + 1}`}
                value={opt}
                onChange={(e) => {
                  const next = [...pollOptions]
                  next[idx] = e.target.value
                  setPollOptions(next)
                }}
                placeholder={`Option ${idx + 1}`}
                required={idx < 2}
              />
            ))}
            {pollOptions.length < 4 && (
              <button
                type="button"
                onClick={() => setPollOptions((prev) => [...prev, ''])}
                className="text-left text-xs font-mono font-bold text-route hover:underline"
              >
                + Add another option
              </button>
            )}
            <div className="flex justify-end gap-2 pt-1">
              <Button type="button" variant="secondary" onClick={() => setIsPollOpen(false)} className="text-xs">Cancel</Button>
              <Button
                type="submit"
                disabled={!pollQuestion.trim() || pollOptions.filter((o) => o.trim()).length < 2}
                className="text-xs"
              >
                Send Poll
              </Button>
            </div>
          </form>
        </Modal>
      )}

      {/* Share Event Modal */}
      {isEventOpen && (
        <Modal isOpen={isEventOpen} onClose={() => setIsEventOpen(false)} title="Share Trip Event">
          <form
            onSubmit={async (e) => {
              e.preventDefault()
              if (!eventTitle.trim()) return
              const payload = `${CARD_PREFIX}${JSON.stringify({
                kind: 'event',
                title: eventTitle.trim(),
                when: eventWhen.trim(),
                where: eventWhere.trim(),
              })}`
              setEventTitle('')
              setEventWhen('')
              setEventWhere('')
              setIsEventOpen(false)
              await sendStructuredMessage(payload)
            }}
            className="flex flex-col gap-3"
          >
            <Input label="Event Title" value={eventTitle} onChange={(e) => setEventTitle(e.target.value)} placeholder="e.g. Sunset Cruise Meetup" required />
            <Input label="Date & Time" value={eventWhen} onChange={(e) => setEventWhen(e.target.value)} placeholder="e.g. Tomorrow at 5:30 PM" />
            <Input label="Location" value={eventWhere} onChange={(e) => setEventWhere(e.target.value)} placeholder="e.g. Mandovi River Jetty" />
            <div className="flex justify-end gap-2 pt-1">
              <Button type="button" variant="secondary" onClick={() => setIsEventOpen(false)} className="text-xs">Cancel</Button>
              <Button type="submit" disabled={!eventTitle.trim()} className="text-xs">Send Event</Button>
            </div>
          </form>
        </Modal>
      )}
    </PageWrapper>
  )
}
