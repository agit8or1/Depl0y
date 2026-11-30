// Login.vue: credentials step, TOTP step, backup codes, errors.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { setActivePinia, createPinia } from 'pinia'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }))
vi.mock('vue-toastification', () => ({ useToast: () => toast }))

const apiMock = vi.hoisted(() => ({
  auth: { login: vi.fn(), login2fa: vi.fn(), getMe: vi.fn(), logout: vi.fn() }
}))
vi.mock('@/services/api', () => ({ default: apiMock, refreshAccessToken: vi.fn() }))

const push = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))

import Login from '@/views/Login.vue'
import { loadMessages } from '@/i18n/index.js'
import en from '@/i18n/en.js'

loadMessages('en', en)

function mountLogin () {
  return mount(Login, { attachTo: document.body })
}

async function submitCredentials (wrapper, username = 'alice', password = 'pw') {
  await wrapper.find('#username').setValue(username)
  await wrapper.find('#password').setValue(password)
  await wrapper.find('form').trigger('submit')
  await flushPromises()
}

beforeEach(() => {
  setActivePinia(createPinia())
  push.mockReset()
  for (const fn of Object.values(apiMock.auth)) fn.mockReset()
  apiMock.auth.getMe.mockResolvedValue({ data: { username: 'alice', role: 'admin' } })
})

describe('Login.vue', () => {
  it('signs in with username and password and opens the dashboard', async () => {
    apiMock.auth.login.mockResolvedValue({ data: { access_token: 'acc' } })
    const wrapper = mountLogin()
    expect(wrapper.find('label[for="username"]').text()).toBe('Username')
    await submitCredentials(wrapper)
    expect(apiMock.auth.login).toHaveBeenCalledWith({ username: 'alice', password: 'pw' })
    expect(push).toHaveBeenCalledWith('/')
    wrapper.unmount()
  })

  it('shows the server error and stays on the form', async () => {
    apiMock.auth.login.mockRejectedValue({ response: { data: { detail: 'Incorrect username or password' } } })
    const wrapper = mountLogin()
    await submitCredentials(wrapper, 'alice', 'bad')
    expect(wrapper.find('.login-error').text()).toBe('Incorrect username or password')
    expect(wrapper.find('#password').exists()).toBe(true)
    expect(push).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('asks for the TOTP code when the account has 2FA and completes the login', async () => {
    apiMock.auth.login.mockResolvedValue({ data: { requires_2fa: true, temp_token: 'tmp-1' } })
    apiMock.auth.login2fa.mockResolvedValue({ data: { access_token: 'acc' } })
    const wrapper = mountLogin()
    await submitCredentials(wrapper)

    expect(wrapper.find('#password').exists()).toBe(false)
    const input = wrapper.find('#totp')
    expect(input.exists()).toBe(true)
    expect(document.activeElement).toBe(input.element)
    const verify = wrapper.find('button[type="submit"]')
    await input.setValue('12345')
    expect(verify.element.disabled).toBe(true)
    await input.setValue('123456')
    expect(verify.element.disabled).toBe(false)

    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(apiMock.auth.login2fa).toHaveBeenCalledWith({ temp_token: 'tmp-1', totp_code: '123456' })
    expect(push).toHaveBeenCalledWith('/')
    wrapper.unmount()
  })

  it('clears a wrong TOTP code and shows the error', async () => {
    apiMock.auth.login.mockResolvedValue({ data: { requires_2fa: true, temp_token: 'tmp-1' } })
    apiMock.auth.login2fa.mockRejectedValue({ response: { data: { detail: 'Invalid 2FA code' } } })
    const wrapper = mountLogin()
    await submitCredentials(wrapper)
    await wrapper.find('#totp').setValue('000000')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.find('.login-error').text()).toBe('Invalid 2FA code')
    expect(wrapper.find('#totp').element.value).toBe('')
    expect(push).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('accepts a backup code (sent upper-case) instead of a TOTP code', async () => {
    apiMock.auth.login.mockResolvedValue({ data: { requires_2fa: true, temp_token: 'tmp-1' } })
    apiMock.auth.login2fa.mockResolvedValue({ data: { access_token: 'acc' } })
    const wrapper = mountLogin()
    await submitCredentials(wrapper)
    await wrapper.find('.twofa-footer .btn-link').trigger('click')
    expect(wrapper.find('#totp').exists()).toBe(false)
    const backup = wrapper.find('#backup')
    expect(backup.attributes('maxlength')).toBe('8')
    await backup.setValue('abcd1234')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(apiMock.auth.login2fa).toHaveBeenCalledWith({ temp_token: 'tmp-1', totp_code: 'ABCD1234' })
    wrapper.unmount()
  })

  it('goes back to the credentials step and forgets the challenge', async () => {
    apiMock.auth.login.mockResolvedValue({ data: { requires_2fa: true, temp_token: 'tmp-1' } })
    const wrapper = mountLogin()
    await submitCredentials(wrapper)
    await wrapper.find('.btn-link-secondary').trigger('click')
    expect(wrapper.find('#username').exists()).toBe(true)
    expect(wrapper.find('#totp').exists()).toBe(false)
    wrapper.unmount()
  })
})
