//
//  VIGILHotspot.m
//  VIGILApp
//
//  APP_SETUP_V1: joins the VIGIL box's own setup Wi-Fi with one tap. iOS shows
//  its "Join Wi-Fi network?" prompt, so nobody has to open Settings.
//  Needs the Hotspot Configuration capability (paid Apple Developer team).
//  Without it, join() rejects and the app shows the Settings steps instead.
//
#import <React/RCTBridgeModule.h>
#import <NetworkExtension/NetworkExtension.h>

@interface VIGILHotspot : NSObject <RCTBridgeModule>
@end

@implementation VIGILHotspot

RCT_EXPORT_MODULE();

+ (BOOL)requiresMainQueueSetup { return NO; }

RCT_EXPORT_METHOD(join:(NSString *)ssid
                  password:(NSString *)password
                  resolver:(RCTPromiseResolveBlock)resolve
                  rejecter:(RCTPromiseRejectBlock)reject)
{
  NEHotspotConfiguration *cfg = [[NEHotspotConfiguration alloc] initWithSSID:ssid passphrase:password isWEP:NO];
  // BOX_SETUP_V2: joinOnce=NO. With YES, iOS drops the box the moment VIGIL is not in front
  // (the iOS join prompt itself can do that) and sometimes reports a join that never happened.
  // The app removes this network with leave() when setup ends or is closed, so the phone still
  // goes back to the home Wi-Fi.
  cfg.joinOnce = NO;
  // JOIN_CLEAN_V1: a configuration iOS kept from an earlier try (older password, a network that was
  // off at the time) is a known cause of instant "Unable to join"; forget it, give iOS a moment, then
  // apply the fresh one. Internal or unknown errors (iOS bugs reported on Apple's forums) get one
  // quiet retry 3 s later before the app hears about them.
  NEHotspotConfigurationManager *mgr = [NEHotspotConfigurationManager sharedManager];
  [mgr removeConfigurationForSSID:ssid];
  __block int tries = 0;
  __block void (^attempt)(void);
  attempt = ^{
    tries++;
    [mgr applyConfiguration:cfg completionHandler:^(NSError *error) {
      BOOL ours = error && [error.domain isEqualToString:NEHotspotConfigurationErrorDomain];
      if (!error || (ours && error.code == NEHotspotConfigurationErrorAlreadyAssociated)) { resolve(@YES); attempt = nil; return; }
      if (ours && tries < 2 && (error.code == NEHotspotConfigurationErrorInternal ||
                                error.code == NEHotspotConfigurationErrorUnknown ||
                                error.code == NEHotspotConfigurationErrorSystemConfiguration)) {
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3 * NSEC_PER_SEC)), dispatch_get_main_queue(), attempt);
        return;
      }
      reject([NSString stringWithFormat:@"%ld", (long)error.code], error.localizedDescription, error);
      attempt = nil;
    }];
  };
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.8 * NSEC_PER_SEC)), dispatch_get_main_queue(), attempt);
}

RCT_EXPORT_METHOD(leave:(NSString *)ssid)
{
  [[NEHotspotConfigurationManager sharedManager] removeConfigurationForSSID:ssid];
}

@end
