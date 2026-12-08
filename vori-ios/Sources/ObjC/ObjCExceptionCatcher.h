#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

/// The one place an Objective-C exception can be caught in this app.
///
/// AVAudioEngine reports a bad graph mutation — a detach, attach, connect or
/// tap on a graph a route change has just reconfigured — by raising an
/// NSException, not by returning an error. Swift cannot catch one, so the
/// process aborts. Every graph mutation in `MicBridge` runs inside this, so
/// a raise becomes a logged, failed attempt and a retry instead.
@interface ObjCExceptionCatcher : NSObject

/// Runs `block`. Returns YES if it finished; NO if it raised, with the
/// exception's name and reason in `error` (domain `ai.ginu.objc-exception`).
+ (BOOL)run:(NS_NOESCAPE void (^)(void))block error:(NSError *_Nullable *_Nullable)error
    NS_SWIFT_NAME(run(_:));

@end

NS_ASSUME_NONNULL_END
