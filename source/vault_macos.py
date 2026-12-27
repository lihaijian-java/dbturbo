"""macOS task protection. Only a random data key is added to the user's Keychain."""
import ctypes as c
import functools
import os
from dump import require, Stop

# These identifiers must match the ones used to protect existing jobs.
SERVICE=b'io.github.sqlrestorekit.desktop'
ACCOUNT=b'local-task-encryption-v1'
AAD=b'SqlRestoreKit/local-v1'


def api():
    security=c.CDLL('/System/Library/Frameworks/Security.framework/Security')
    ptr=c.c_void_p
    uint=c.c_uint32
    p= c.POINTER
    fields=[ptr,uint,c.c_char_p,uint,c.c_char_p]
    security.SecKeychainFindGenericPassword.argtypes=fields+[p(uint),p(ptr),ptr]
    security.SecKeychainAddGenericPassword.argtypes=fields+[uint,ptr,ptr]
    security.SecKeychainItemFreeContent.argtypes=[ptr,ptr]
    for f in (security.SecKeychainFindGenericPassword,security.SecKeychainAddGenericPassword,
              security.SecKeychainItemFreeContent):
        f.restype=c.c_int32
    return security


@functools.lru_cache(maxsize=2)
def account_key(allow_create):
    lib=api()
    args=(None,len(SERVICE),SERVICE,len(ACCOUNT),ACCOUNT)
    def read():
        count,buf=c.c_uint32(),c.c_void_p()
        rc=lib.SecKeychainFindGenericPassword(*args,c.byref(count),c.byref(buf),None)
        if rc==-25300:return None
        require(rc==0 and buf.value,'请在本机解锁钥匙串并允许读取 DBTurbo 的任务密钥。')
        try:
            require(count.value==32,'本机任务密钥长度错误。')
            return c.string_at(buf,32)
        finally:
            lib.SecKeychainItemFreeContent(None,buf)
    result=read()
    if result is None and allow_create:
        data=c.create_string_buffer(os.urandom(32),32)
        try:rc=lib.SecKeychainAddGenericPassword(*args,32,c.cast(data,c.c_void_p),None)
        finally:c.memset(data,0,32)
        require(rc in (0,-25299),'未能在钥匙串创建任务密钥，请检查本机权限。')
        result=read()
    require(result is not None,'钥匙串中缺少原任务的加密密钥，无法读取记录。')
    return result


def protect(data,*,decrypt=False):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
    require(len(data)<128*1024*1024,'本机任务文件过大。')
    aes=AESGCM(account_key(not decrypt))
    if not decrypt:
        nonce=os.urandom(12)
        return nonce+aes.encrypt(nonce,data,AAD)
    require(len(data)>=28,'本机任务文件不完整。')
    try:return aes.decrypt(data[:12],data[12:],AAD)
    except InvalidTag:raise Stop('本机任务文件校验失败，已停止读取。') from None
