#import "AppDelegate.h"
#import "VIGILObserver.h"

#import <React/RCTBundleURLProvider.h>
#import <React/RCTLinkingManager.h>
#import <React/RCTBridgeModule.h>
#import <React/RCTViewManager.h>
#import <React/RCTConvert.h>
#import <UserNotifications/UserNotifications.h>
#include <signal.h>
#include <fcntl.h>
#include <unistd.h>

// APPLE_PUSH_V1: alerts arrive as notifications from the VIGIL app itself.
// Needs the Push Notifications capability (paid Apple Developer team). Without
// it, register() rejects and the app keeps working, just without app alerts.
static NSString *gPushToken = nil;
static NSMutableArray *gPushWaiters = nil;
static NSDictionary *gOpenedFrom = nil;   // OPEN_FROM_ALERT_V1: the notification the person tapped

static NSObject *VIGILPushLock(void) {
  static NSObject *lock; static dispatch_once_t once;
  dispatch_once(&once, ^{ lock = [NSObject new]; gPushWaiters = [NSMutableArray new]; });
  return lock;
}

static void VIGILPushDeliver(NSString *token, NSError *err) {
  NSArray *waiters;
  @synchronized (VIGILPushLock()) {
    if (token) gPushToken = token;
    waiters = [gPushWaiters copy];
    [gPushWaiters removeAllObjects];
  }
  for (NSArray *w in waiters) {
    if (token) ((RCTPromiseResolveBlock)w[0])(token);
    else ((RCTPromiseRejectBlock)w[1])(@"push", err.localizedDescription ?: @"no token", err);
  }
}

@interface VIGILPush : NSObject <RCTBridgeModule>
@end

@implementation VIGILPush
RCT_EXPORT_MODULE();
+ (BOOL)requiresMainQueueSetup { return NO; }

RCT_EXPORT_METHOD(enable:(RCTPromiseResolveBlock)resolve rejecter:(RCTPromiseRejectBlock)reject)
{
  UNAuthorizationOptions opts = UNAuthorizationOptionAlert | UNAuthorizationOptionSound | UNAuthorizationOptionBadge;
  [[UNUserNotificationCenter currentNotificationCenter] requestAuthorizationWithOptions:opts
      completionHandler:^(BOOL granted, NSError *error) {
    if (!granted) { reject(@"denied", @"Notifications are turned off for VIGIL", error); return; }
    @synchronized (VIGILPushLock()) {
      [gPushWaiters addObject:@[[resolve copy], [reject copy]]];
    }
    dispatch_async(dispatch_get_main_queue(), ^{
      [[UIApplication sharedApplication] registerForRemoteNotifications];
    });
  }];
}

RCT_EXPORT_METHOD(status:(RCTPromiseResolveBlock)resolve rejecter:(RCTPromiseRejectBlock)reject)
{
  [[UNUserNotificationCenter currentNotificationCenter] getNotificationSettingsWithCompletionHandler:^(UNNotificationSettings *st) {
    UNAuthorizationStatus a = st.authorizationStatus;
    resolve(a == UNAuthorizationStatusAuthorized || a == UNAuthorizationStatusProvisional ? @"on"
            : a == UNAuthorizationStatusDenied ? @"off" : @"ask");
  }];
}

// OPEN_FROM_ALERT_V1: which camera and kind of alert the app was opened from (once), or nil.
RCT_EXPORT_METHOD(takeOpened:(RCTPromiseResolveBlock)resolve rejecter:(RCTPromiseRejectBlock)reject)
{
  NSDictionary *d = nil;
  @synchronized (VIGILPushLock()) { d = gOpenedFrom; gOpenedFrom = nil; }
  resolve(d ?: [NSNull null]);
}

RCT_EXPORT_METHOD(openSettings)
{
  dispatch_async(dispatch_get_main_queue(), ^{
    [[UIApplication sharedApplication] openURL:[NSURL URLWithString:UIApplicationOpenSettingsURLString]
                                       options:@{} completionHandler:nil];
  });
}
@end

// HAPTICS_V1: the small taps iOS apps give on real moments (a save, a camera switch, a fall alert).
// Only those moments; never on every button.
@interface VIGILHaptics : NSObject <RCTBridgeModule>
@end

@implementation VIGILHaptics
RCT_EXPORT_MODULE();
+ (BOOL)requiresMainQueueSetup { return NO; }

RCT_EXPORT_METHOD(tap:(NSString *)kind)
{
  dispatch_async(dispatch_get_main_queue(), ^{
    if ([kind isEqualToString:@"success"] || [kind isEqualToString:@"warning"] || [kind isEqualToString:@"error"]) {
      UINotificationFeedbackGenerator *g = [UINotificationFeedbackGenerator new];
      [g prepare];
      [g notificationOccurred:[kind isEqualToString:@"success"] ? UINotificationFeedbackTypeSuccess
                              : [kind isEqualToString:@"warning"] ? UINotificationFeedbackTypeWarning
                              : UINotificationFeedbackTypeError];
    } else if ([kind isEqualToString:@"selection"]) {
      UISelectionFeedbackGenerator *g = [UISelectionFeedbackGenerator new];
      [g prepare];
      [g selectionChanged];
    } else {
      UIImpactFeedbackGenerator *g = [[UIImpactFeedbackGenerator alloc] initWithStyle:
        [kind isEqualToString:@"medium"] ? UIImpactFeedbackStyleMedium : UIImpactFeedbackStyleLight];
      [g prepare];
      [g impactOccurred];
    }
  });
}
@end

// SF_SYMBOLS_V1: Apple's own icons (SF Symbols), drawn by iOS at the weight and size of the text
// next to them, instead of hand-drawn or emoji icons.
@interface VIGILSymbolView : UIImageView
@property (nonatomic, copy) NSString *name;
@property (nonatomic, copy) NSString *weight;
@property (nonatomic, assign) CGFloat size;
@end

@implementation VIGILSymbolView
- (instancetype)init {
  if ((self = [super init])) { self.contentMode = UIViewContentModeCenter; _size = 17; _weight = @"regular"; }
  return self;
}
- (void)redraw {
  if (!self.name.length) { self.image = nil; return; }
  NSDictionary *w = @{@"ultralight": @(UIImageSymbolWeightUltraLight), @"thin": @(UIImageSymbolWeightThin),
                      @"light": @(UIImageSymbolWeightLight), @"regular": @(UIImageSymbolWeightRegular),
                      @"medium": @(UIImageSymbolWeightMedium), @"semibold": @(UIImageSymbolWeightSemibold),
                      @"bold": @(UIImageSymbolWeightBold), @"heavy": @(UIImageSymbolWeightHeavy)};
  UIImageSymbolConfiguration *c = [UIImageSymbolConfiguration configurationWithPointSize:self.size
                                     weight:(UIImageSymbolWeight)[(w[self.weight] ?: w[@"regular"]) integerValue]];
  self.image = [UIImage systemImageNamed:self.name withConfiguration:c];
}
- (void)setName:(NSString *)name { _name = [name copy]; [self redraw]; }
- (void)setWeight:(NSString *)weight { _weight = [weight copy]; [self redraw]; }
- (void)setSize:(CGFloat)size { _size = size; [self redraw]; }
@end

@interface VIGILSymbolManager : RCTViewManager
@end

@implementation VIGILSymbolManager
RCT_EXPORT_MODULE(VIGILSymbol)
- (UIView *)view { return [VIGILSymbolView new]; }
RCT_EXPORT_VIEW_PROPERTY(name, NSString)
RCT_EXPORT_VIEW_PROPERTY(weight, NSString)
RCT_EXPORT_VIEW_PROPERTY(size, CGFloat)
RCT_CUSTOM_VIEW_PROPERTY(color, UIColor, VIGILSymbolView)
{
  view.tintColor = json ? [RCTConvert UIColor:json] : nil;
}
@end

// CRASH_CATCH_V1: crashes in iOS code (not only JavaScript) are noted on the phone at the moment
// they happen and handed to the app the next time it opens, so "Report a problem" can send them.
static NSString *VIGILCrashPath(void) {
  NSString *dir = NSSearchPathForDirectoriesInDomains(NSApplicationSupportDirectory, NSUserDomainMask, YES).firstObject;
  [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
  return [dir stringByAppendingPathComponent:@"vigil-native-crash.txt"];
}
static int gCrashFd = -1;
static NSUncaughtExceptionHandler *gPrevExceptionHandler = NULL;
static void VIGILOnException(NSException *e) {
  NSArray *frames = [e.callStackSymbols subarrayWithRange:NSMakeRange(0, MIN((NSUInteger)8, e.callStackSymbols.count))];
  NSString *s = [NSString stringWithFormat:@"iOS exception %@: %@ | %@", e.name, e.reason,
                 [frames componentsJoinedByString:@" | "]];
  [s writeToFile:VIGILCrashPath() atomically:YES encoding:NSUTF8StringEncoding error:nil];
  if (gPrevExceptionHandler) gPrevExceptionHandler(e);
}
static void VIGILOnSignal(int sig) {
  if (gCrashFd >= 0) {   // only async-signal-safe calls in here
    const char *m = sig == SIGSEGV ? "iOS crash: SIGSEGV (bad memory access)" : sig == SIGBUS ? "iOS crash: SIGBUS (bad memory access)"
                  : sig == SIGABRT ? "iOS crash: SIGABRT (abort)" : sig == SIGILL ? "iOS crash: SIGILL" : "iOS crash: SIGFPE";
    size_t n = 0; while (m[n]) n++;
    ssize_t w = write(gCrashFd, m, n); (void)w;
    close(gCrashFd); gCrashFd = -1;
  }
  signal(sig, SIG_DFL);
  raise(sig);
}
static void VIGILInstallCrashCatch(void) {
  gPrevExceptionHandler = NSGetUncaughtExceptionHandler();
  NSSetUncaughtExceptionHandler(&VIGILOnException);
  NSString *sigPath = [VIGILCrashPath() stringByAppendingString:@".sig"];
  gCrashFd = open(sigPath.fileSystemRepresentation, O_WRONLY | O_CREAT | O_APPEND, 0644);
  int sigs[] = {SIGSEGV, SIGBUS, SIGABRT, SIGILL, SIGFPE};
  for (int i = 0; i < 5; i++) signal(sigs[i], VIGILOnSignal);
}

@interface VIGILCrash : NSObject <RCTBridgeModule>
@end

@implementation VIGILCrash
RCT_EXPORT_MODULE();
+ (BOOL)requiresMainQueueSetup { return NO; }
// The crash noted last time, or nil. It stays until clear() is called after it was sent, so a crash
// noted while the phone is offline is not lost.
RCT_EXPORT_METHOD(peek:(RCTPromiseResolveBlock)resolve rejecter:(RCTPromiseRejectBlock)reject)
{
  NSString *p = VIGILCrashPath(), *ps = [p stringByAppendingString:@".sig"];
  NSString *a = [NSString stringWithContentsOfFile:p encoding:NSUTF8StringEncoding error:nil];
  NSString *b = [NSString stringWithContentsOfFile:ps encoding:NSUTF8StringEncoding error:nil];
  NSString *out = a.length ? a : (b.length ? b : nil);
  resolve(out ?: [NSNull null]);
}

RCT_EXPORT_METHOD(clear)
{
  NSString *p = VIGILCrashPath(), *ps = [p stringByAppendingString:@".sig"];
  [[NSFileManager defaultManager] removeItemAtPath:p error:nil];
  if (gCrashFd >= 0) { ftruncate(gCrashFd, 0); lseek(gCrashFd, 0, SEEK_SET); }   // keep it open for the next crash
  else [[NSFileManager defaultManager] removeItemAtPath:ps error:nil];
}
@end

@interface AppDelegate () <UNUserNotificationCenterDelegate>
@end

@implementation AppDelegate

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions
{
  VIGILInstallCrashCatch();   // CRASH_CATCH_V1
  self.moduleName = @"VIGILApp";
  // You can add your custom initial props in the dictionary below.
  // They will be passed down to the ViewController used by React Native.
  self.initialProps = @{};

  
  [VIGILObserver enableBackgroundDelivery];
  [UNUserNotificationCenter currentNotificationCenter].delegate = self;   // APPLE_PUSH_V1: show alerts while VIGIL is open too
  return [super application:application didFinishLaunchingWithOptions:launchOptions];
}

- (void)application:(UIApplication *)application didRegisterForRemoteNotificationsWithDeviceToken:(NSData *)deviceToken
{
  const unsigned char *b = (const unsigned char *)deviceToken.bytes;
  NSMutableString *hex = [NSMutableString stringWithCapacity:deviceToken.length * 2];
  for (NSUInteger i = 0; i < deviceToken.length; i++) { [hex appendFormat:@"%02x", b[i]]; }
  VIGILPushDeliver(hex, nil);
}

- (void)application:(UIApplication *)application didFailToRegisterForRemoteNotificationsWithError:(NSError *)error
{
  VIGILPushDeliver(nil, error);
}

- (void)userNotificationCenter:(UNUserNotificationCenter *)center
       willPresentNotification:(UNNotification *)notification
         withCompletionHandler:(void (^)(UNNotificationPresentationOptions))completionHandler
{
  completionHandler(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList |
                    UNNotificationPresentationOptionSound);
}

- (void)userNotificationCenter:(UNUserNotificationCenter *)center
didReceiveNotificationResponse:(UNNotificationResponse *)response
         withCompletionHandler:(void (^)(void))completionHandler
{
  NSDictionary *u = response.notification.request.content.userInfo;
  NSMutableDictionary *d = [NSMutableDictionary new];
  if ([u[@"site"] isKindOfClass:[NSString class]]) d[@"site"] = u[@"site"];
  if ([u[@"kind"] isKindOfClass:[NSString class]]) d[@"kind"] = u[@"kind"];
  @synchronized (VIGILPushLock()) { gOpenedFrom = d; }
  completionHandler();
}

- (NSURL *)sourceURLForBridge:(RCTBridge *)bridge
{
  return [self bundleURL];
}

- (NSURL *)bundleURL
{
#if DEBUG
  return [[RCTBundleURLProvider sharedSettings] jsBundleURLForBundleRoot:@"index"];
#else
  return [[NSBundle mainBundle] URLForResource:@"main" withExtension:@"jsbundle"];
#endif
}

@end

// SCENE_LIFECYCLE_V1: the current iOS SDK refuses to launch apps without a
// UIScene life cycle. React Native 0.74 still builds its window in the app
// delegate, so this scene delegate moves that window's root view controller
// into a window attached to the scene.
@interface SceneDelegate : UIResponder <UIWindowSceneDelegate>
@property (nonatomic, strong) UIWindow *window;
@end

@implementation SceneDelegate

- (void)scene:(UIScene *)scene
    willConnectToSession:(UISceneSession *)session
                 options:(UISceneConnectionOptions *)connectionOptions
{
  if (![scene isKindOfClass:[UIWindowScene class]]) {
    return;
  }
  AppDelegate *app = (AppDelegate *)[UIApplication sharedApplication].delegate;
  UIViewController *root = app.window.rootViewController;
  app.window.rootViewController = nil;
  UIWindow *window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
  window.rootViewController = root;
  self.window = window;
  app.window = window;
  [window makeKeyAndVisible];
  // APP_SETUP_V1: the app was opened by scanning the setup card's QR code.
  NSURL *url = connectionOptions.URLContexts.anyObject.URL;
  if (url) {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2.5 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
      [RCTLinkingManager application:[UIApplication sharedApplication] openURL:url options:@{}];
    });
  }
}

- (void)scene:(UIScene *)scene openURLContexts:(NSSet<UIOpenURLContext *> *)URLContexts
{
  NSURL *url = URLContexts.anyObject.URL;
  if (url) {
    [RCTLinkingManager application:[UIApplication sharedApplication] openURL:url options:@{}];
  }
}

@end
