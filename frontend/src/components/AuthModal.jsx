import { Lock, Mail, ShieldCheck, X } from 'lucide-react';
import { useState } from 'react';
import { authApi } from '../lib/api';

const AuthModal = ({ isOpen, onClose, onAuthenticated }) => {
  const [mode, setMode] = useState('login'); // 'login' | 'signup'
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [info, setInfo] = useState('');

  if (!isOpen) return null;

  const resetMessages = () => {
    setError('');
    setInfo('');
  };

  const switchMode = (nextMode) => {
    setMode(nextMode);
    resetMessages();
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    resetMessages();

    const trimmedEmail = email.trim();
    if (!trimmedEmail || !password) {
      setError('Please enter your email and password.');
      return;
    }
    if (password.length < 8) {
      setError('Password must be at least 8 characters.');
      return;
    }

    setSubmitting(true);
    try {
      if (mode === 'login') {
        const data = await authApi.login(trimmedEmail, password);
        onAuthenticated(data.user);
        setPassword('');
        onClose();
      } else {
        const data = await authApi.signup(trimmedEmail, password);
        if (data.needs_confirmation) {
          setInfo(data.message || 'Check your email to confirm your account, then sign in.');
          setMode('login');
          setPassword('');
        } else if (data.user) {
          onAuthenticated(data.user);
          setPassword('');
          onClose();
        }
      }
    } catch (err) {
      setError(err.message || 'Authentication failed. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-modal-backdrop" onClick={onClose}>
      <div className="auth-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <div className="auth-modal-header">
          <div className="auth-modal-title-group">
            <ShieldCheck size={18} style={{ color: 'var(--color-accent)' }} />
            <h2>{mode === 'login' ? 'Sign in to SheetX' : 'Create your private workspace'}</h2>
          </div>
          <button type="button" className="btn-icon" onClick={onClose} title="Close">
            <X size={16} />
          </button>
        </div>

        <p className="auth-modal-subtitle">
          {mode === 'login'
            ? 'Access your private sheets securely. Demo sheets remain open to everyone.'
            : 'Sign up to store personal spreadsheets privately behind Supabase JWT authentication.'}
        </p>

        <div className="auth-mode-tabs">
          <button
            type="button"
            className={`auth-mode-tab ${mode === 'login' ? 'active' : ''}`}
            onClick={() => switchMode('login')}
            disabled={submitting}
          >
            Sign In
          </button>
          <button
            type="button"
            className={`auth-mode-tab ${mode === 'signup' ? 'active' : ''}`}
            onClick={() => switchMode('signup')}
            disabled={submitting}
          >
            Sign Up
          </button>
        </div>

        <form onSubmit={handleSubmit} className="auth-form">
          <label className="auth-field">
            <span>Email</span>
            <div className="auth-input-wrap">
              <Mail size={14} />
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                autoComplete="email"
                required
                disabled={submitting}
              />
            </div>
          </label>

          <label className="auth-field">
            <span>Password</span>
            <div className="auth-input-wrap">
              <Lock size={14} />
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Minimum 8 characters"
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                minLength={8}
                required
                disabled={submitting}
              />
            </div>
          </label>

          {error && <div className="auth-alert auth-alert-error">{error}</div>}
          {info && <div className="auth-alert auth-alert-info">{info}</div>}

          <button type="submit" className="btn btn-primary auth-submit-btn" disabled={submitting}>
            {submitting
              ? (mode === 'login' ? 'Signing in...' : 'Creating account...')
              : (mode === 'login' ? 'Sign In' : 'Create Account')}
          </button>
        </form>
      </div>
    </div>
  );
};

export default AuthModal;
