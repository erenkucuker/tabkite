#import <WebKit/WebKit.h>
#import <Security/Security.h>
#import <objc/runtime.h>

// WebKit otherwise asks the login keychain for the application's WebCrypto
// master key, even for a non-persistent store. Never persist or share this key.
@interface WKWebsiteDataStore (TabkiteDelegate)
@property (nonatomic, weak) id _delegate;
@end

@interface TabkiteEphemeralStore : NSObject
@property (nonatomic, strong) NSData *key;
@property (nonatomic, copy) void (^onUse)(void);
@end

@implementation TabkiteEphemeralStore
- (void)webCryptoMasterKey:(void (^)(NSData *))completionHandler {
    self.onUse();
    completionHandler(self.key);
}
@end

// Scope the noninteractive policy to the worker, never the user's keychain.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
static BOOL DisableKeychainUI(void) {
    Boolean enabled = true;
    return SecKeychainSetUserInteractionAllowed(false) == errSecSuccess &&
        SecKeychainGetUserInteractionAllowed(&enabled) == errSecSuccess && !enabled;
}
#pragma clang diagnostic pop

static BOOL UseEphemeralKey(WKWebsiteDataStore *store, void (^onUse)(void)) {
    if (@available(macOS 15, *)) {
        if (![store respondsToSelector:@selector(set_delegate:)] ||
            ![store respondsToSelector:@selector(_delegate)] || store._delegate) return NO;
        // WebCore's SerializedCryptoKeyWrap requires a 16-byte master key.
        NSMutableData *key = [NSMutableData dataWithLength:16];
        if (SecRandomCopyBytes(kSecRandomDefault, key.length, key.mutableBytes) != errSecSuccess) return NO;
        TabkiteEphemeralStore *delegate = [TabkiteEphemeralStore new];
        delegate.key = key;
        delegate.onUse = onUse;
        // WKWebsiteDataStore only keeps a weak reference. WebKit may still
        // be finishing a request after a tab closes, so retain with the store.
        static char owner;
        objc_setAssociatedObject(store, &owner, delegate, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        store._delegate = delegate;
        return store._delegate == delegate;
    }
    // Older systems can still browse noninteractively, but cannot safely
    // participate in an isolated WebCrypto test run.
    return !getenv("TABKITE_EVENTS");
}
