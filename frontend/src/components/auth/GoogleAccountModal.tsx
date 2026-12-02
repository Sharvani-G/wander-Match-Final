import React, { useEffect, useState } from 'react'
import { Modal } from '../ui/Modal'
import { Button } from '../ui/Button'
import { Input } from '../ui/Input'
import { getDemoAccounts, googleLocalLogin, type DemoAccount } from '../../lib/api'

export interface GoogleAccountModalProps {
  isOpen: boolean
  onClose: () => void
  initialEmail?: string
  onAccountReady: (account: {
    usrId: string
    email: string
    displayName: string
    isNew?: boolean
  }) => Promise<void> | void
}

export const GoogleAccountModal: React.FC<GoogleAccountModalProps> = ({
  isOpen,
  onClose,
  initialEmail = '',
  onAccountReady,
}) => {
  const [demoAccounts, setDemoAccounts] = useState<DemoAccount[]>([])
  const [emailInput, setEmailInput] = useState(initialEmail)
  const [nameInput, setNameInput] = useState('')
  const [loading, setLoading] = useState(false)
  const [errorMsg, setErrorMsg] = useState('')

  useEffect(() => {
    if (!isOpen) return
    setEmailInput(initialEmail)
    setErrorMsg('')
    getDemoAccounts()
      .then((accounts) => setDemoAccounts(accounts || []))
      .catch(() => setDemoAccounts([]))
  }, [isOpen, initialEmail])

  const handlePickExisting = async (acc: { usrId: string; email: string; displayName: string }) => {
    setLoading(true)
    setErrorMsg('')
    try {
      await onAccountReady({
        usrId: acc.usrId,
        email: acc.email,
        displayName: acc.displayName,
        isNew: false,
      })
      onClose()
    } catch (err: any) {
      setErrorMsg(err?.message || 'Could not sign in with that account.')
    } finally {
      setLoading(false)
    }
  }

  const handleGoogleEmailSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanEmail = emailInput.trim().toLowerCase()
    if (!cleanEmail || !cleanEmail.includes('@')) {
      setErrorMsg('Please enter a valid Google email address.')
      return
    }
    setLoading(true)
    setErrorMsg('')
    try {
      const res = await googleLocalLogin({
        email: cleanEmail,
        displayName: nameInput.trim() || undefined,
      })
      await onAccountReady(res)
      onClose()
    } catch (err: any) {
      setErrorMsg(err?.message || 'Could not sign in with Google email.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <Modal isOpen={isOpen} onClose={onClose} title="Choose an Account">
      <div className="flex flex-col gap-4">
        <p className="text-xs font-sans text-slate bg-paper border border-slate-light rounded-[8px] p-3">
          Local dev mode is active (no live Clerk Google OAuth key in{' '}
          <code className="font-mono text-ink">frontend/.env.local</code>). Pick a demo account
          below or enter your Google email to continue.
        </p>

        {errorMsg && (
          <div className="bg-rose-50 border border-rose-200 text-rose-700 text-xs p-2.5 rounded-md font-sans">
            {errorMsg}
          </div>
        )}

        {demoAccounts.length > 0 && (
          <div className="flex flex-col gap-2">
            <span className="text-[11px] font-mono uppercase font-semibold text-slate">
              Seeded Traveler Accounts
            </span>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 max-h-40 overflow-y-auto">
              {demoAccounts.map((acc) => (
                <button
                  key={acc.usrId}
                  type="button"
                  disabled={loading}
                  onClick={() => handlePickExisting(acc)}
                  className="text-left px-3 py-2 rounded-[8px] border border-slate-light bg-paper hover:border-route transition-all"
                >
                  <div className="text-xs font-sans font-semibold text-ink truncate">
                    {acc.displayName}
                  </div>
                  <div className="text-[11px] font-mono text-slate truncate">{acc.email}</div>
                </button>
              ))}
            </div>
          </div>
        )}

        <form
          onSubmit={handleGoogleEmailSubmit}
          autoComplete="on"
          className="flex flex-col gap-3 pt-2 border-t border-slate-light"
        >
          <span className="text-[11px] font-mono uppercase font-semibold text-slate">
            Or continue with your email
          </span>
          <Input
            label="Google / Email Address"
            name="email"
            type="email"
            autoComplete="email"
            value={emailInput}
            onChange={(e) => setEmailInput(e.target.value)}
            placeholder="you@gmail.com"
            required
          />
          <Input
            label="Display Name (for new accounts)"
            name="name"
            type="text"
            autoComplete="name"
            value={nameInput}
            onChange={(e) => setNameInput(e.target.value)}
            placeholder="Your Name"
          />
          <Button type="submit" disabled={loading} className="py-2.5 text-xs font-semibold">
            {loading ? 'Signing in...' : 'Continue with This Account'}
          </Button>
        </form>
      </div>
    </Modal>
  )
}
