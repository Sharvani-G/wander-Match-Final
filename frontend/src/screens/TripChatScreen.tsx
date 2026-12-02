import React, { useState, useRef, useEffect } from 'react'
import { useParams } from 'react-router-dom'
import { PageWrapper } from '../components/layout/PageWrapper'
import { Button } from '../components/ui/Button'
import { useAuthContext } from '../context/AuthContext'
import { useTripContext } from '../context/TripContext'
import { getChatMessages, sendChatMessage, getTrip, type ChatMessage } from '../lib/api'
import { Paperclip, Send, Reply, X } from 'lucide-react'

const formatMessageTime = (iso?: string): string => {
  if (!iso) return ''
  const normalized = iso.includes('T') ? iso : iso.replace(' ', 'T') + 'Z'
  const date = new Date(normalized)
  if (isNaN(date.getTime())) return ''
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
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

  const messagesEndRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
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

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanText = inputText.trim()
    if (!cleanText || isSending) return

    const activeReply = replyingTo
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
            content: activeReply.text,
          }
        : null,
    }

    setMessages((prev) => [...prev, optimisticMsg])
    setInputText('')
    setReplyingTo(null)
    setIsSending(true)

    try {
      const saved = await sendChatMessage(
        {
          trpId,
          text: cleanText,
          replyToMessageId: activeReply?.msgId,
          replyToSender: activeReply?.displayName,
          replyToContent: activeReply?.text,
        },
        getToken
      )
      setMessages((prev) => prev.map((m) => (m.msgId === tempId ? saved : m)))
    } catch (err: any) {
      setMessages((prev) => prev.filter((m) => m.msgId !== tempId))
      setInputText(cleanText)
      setReplyingTo(activeReply)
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
                            {msg.replyTo.content}
                          </div>
                        </button>
                      )}
                      <span className="whitespace-pre-wrap break-words">{msg.text}</span>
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
                <div className="text-xs font-sans text-slate truncate">{replyingTo.text}</div>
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

          <form
            onSubmit={handleSend}
            className="bg-card border border-slate-light p-2.5 rounded-[12px] flex items-center gap-3 shadow-xs"
          >
            <button
              type="button"
              className="p-2 text-slate hover:text-ink rounded-full"
              title="Attach file"
            >
              <Paperclip className="w-4 h-4" />
            </button>
            <input
              ref={inputRef}
              type="text"
              placeholder={replyingTo ? 'Type your reply...' : 'Type a message...'}
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              className="flex-1 bg-transparent border-none outline-none text-sm text-ink font-sans px-2"
            />
            <Button
              type="submit"
              disabled={!inputText.trim() || isSending}
              className="rounded-[8px] px-3.5 py-2 min-h-[38px] flex items-center justify-center"
            >
              <Send className="w-4 h-4" />
            </Button>
          </form>
        </div>
      </div>
    </PageWrapper>
  )
}
