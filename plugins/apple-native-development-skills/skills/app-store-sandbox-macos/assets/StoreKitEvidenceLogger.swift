import Foundation
import OSLog
import StoreKit

enum StoreKitEvidenceLogger {
    private struct Evidence: Encodable {
        let schemaVersion: Int
        let sessionNonce: String
        let launchID: String
        let eventID: String
        let processID: Int32
        let bundleID: String
        let version: String
        let build: String
        let event: String
        let source: String?
        let productID: String
        let productType: String?
        let displayPrice: String?
        let environment: String?
        let entitlementActive: Bool?
        let revoked: Bool?
        let appTransactionBundleID: String?
        let appTransactionVersion: String?
        let appTransactionAppID: UInt64?
        let appTransactionIdentityMatched: Bool?
        let errorType: String?
        let timestamp: String
        let systemUptime: TimeInterval
    }

    private static let argument = "--iap-evidence-session"
    private static let prefix = "IAP_EVIDENCE "
    private static let logger = Logger(
        subsystem: Bundle.main.bundleIdentifier ?? "StoreKitEvidence.UnidentifiedApp",
        category: "StoreKitEvidence"
    )
    private static let sessionNonce = argumentValue()
    private static let launchID = UUID().uuidString.lowercased()

    static var automatesPurchase: Bool {
        sessionNonce != nil
            && ProcessInfo.processInfo.arguments.contains("--iap-evidence-auto-purchase")
    }

    static func productLoaded(_ product: Product) {
        emit(
            event: "product-loaded",
            source: "load",
            productID: product.id,
            productType: String(describing: product.type),
            displayPrice: product.displayPrice
        )
    }

    static func recordAppTransaction(productID: String) async {
        guard sessionNonce != nil else { return }
        do {
            switch try await AppTransaction.shared {
            case .verified(let transaction):
                let bundleID = Bundle.main.bundleIdentifier ?? ""
                let version = Bundle.main.object(
                    forInfoDictionaryKey: "CFBundleShortVersionString"
                ) as? String ?? ""
                let identityMatched = transaction.bundleID == bundleID
                    && transaction.appVersion == version
                emit(
                    event: identityMatched ? "app-transaction-verified" : "failure",
                    source: "app_transaction",
                    productID: productID,
                    environment: transaction.environment.rawValue,
                    appTransactionBundleID: transaction.bundleID,
                    appTransactionVersion: transaction.appVersion,
                    appTransactionAppID: transaction.appID,
                    appTransactionIdentityMatched: identityMatched,
                    errorType: identityMatched ? nil : "AppTransactionIdentityMismatch"
                )
            case .unverified(_, let error):
                failure(source: "app_transaction", productID: productID, error: error)
            }
        } catch {
            failure(source: "app_transaction", productID: productID, error: error)
        }
    }

    static func verified(_ transaction: Transaction, source: String) {
        emit(
            event: "transaction-verified",
            source: source,
            productID: transaction.productID,
            environment: transaction.environment.rawValue,
            entitlementActive: transaction.revocationDate == nil,
            revoked: transaction.revocationDate != nil
        )
    }

    static func entitlementAbsent(productID: String) {
        emit(
            event: "entitlement-absent",
            source: "current_entitlement",
            productID: productID,
            entitlementActive: false
        )
    }

    static func purchaseStarted(productID: String) {
        emit(event: "purchase-started", source: "purchase", productID: productID)
    }

    static func transactionFinished(_ transaction: Transaction, source: String) {
        emit(
            event: "transaction-finished",
            source: source,
            productID: transaction.productID,
            environment: transaction.environment.rawValue,
            entitlementActive: transaction.revocationDate == nil,
            revoked: transaction.revocationDate != nil
        )
    }

    static func restoreStarted(productID: String) {
        emit(event: "restore-started", source: "restore", productID: productID)
    }

    static func restoreCompleted(productID: String) {
        emit(event: "restore-completed", source: "restore", productID: productID)
    }

    static func failure(source: String, productID: String, error: any Error) {
        emit(
            event: "failure",
            source: source,
            productID: productID,
            errorType: String(describing: type(of: error))
        )
    }

    private static func emit(
        event: String,
        source: String?,
        productID: String,
        productType: String? = nil,
        displayPrice: String? = nil,
        environment: String? = nil,
        entitlementActive: Bool? = nil,
        revoked: Bool? = nil,
        appTransactionBundleID: String? = nil,
        appTransactionVersion: String? = nil,
        appTransactionAppID: UInt64? = nil,
        appTransactionIdentityMatched: Bool? = nil,
        errorType: String? = nil
    ) {
        guard let sessionNonce else { return }

        let evidence = Evidence(
            schemaVersion: 1,
            sessionNonce: sessionNonce,
            launchID: launchID,
            eventID: UUID().uuidString.lowercased(),
            processID: ProcessInfo.processInfo.processIdentifier,
            bundleID: Bundle.main.bundleIdentifier ?? "",
            version: Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "",
            build: Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "",
            event: event,
            source: source,
            productID: productID,
            productType: productType,
            displayPrice: displayPrice,
            environment: environment,
            entitlementActive: entitlementActive,
            revoked: revoked,
            appTransactionBundleID: appTransactionBundleID,
            appTransactionVersion: appTransactionVersion,
            appTransactionAppID: appTransactionAppID,
            appTransactionIdentityMatched: appTransactionIdentityMatched,
            errorType: errorType,
            timestamp: ISO8601DateFormatter().string(from: Date()),
            systemUptime: ProcessInfo.processInfo.systemUptime
        )

        guard let data = try? JSONEncoder().encode(evidence),
              let json = String(data: data, encoding: .utf8) else {
            return
        }
        logger.notice("\(prefix, privacy: .public)\(json, privacy: .public)")
    }

    private static func argumentValue() -> String? {
        let arguments = ProcessInfo.processInfo.arguments
        guard let index = arguments.firstIndex(of: argument),
              arguments.indices.contains(index + 1) else {
            return nil
        }
        let value = arguments[index + 1]
        guard value.count >= 8,
              value.count <= 128,
              value.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") }) else {
            return nil
        }
        return value
    }
}
